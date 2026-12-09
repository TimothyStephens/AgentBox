"""Reading a Containerfile the way buildkit does, to find the images a build uses (FROM, COPY/ADD --from,
RUN --mount from=) and the RUN --mount options the gate refuses; plus the image-reference spelling rules.
gate.py re-exports every name here."""
import re
import shlex

from .gate_schema import Deny


def has_registry(ref):
    """The reference names a registry (its first path part has a dot or a port, or is localhost). The one copy
    for the gate; deploycheck.py keeps its own because it is copied alone into sessions."""
    first = ref.split("/", 1)[0]
    return "/" in ref and ("." in first or ":" in first or first == "localhost")


def image_name(ref):
    """A build tag as podman stores it: localhost/<name>:<tag> unless a registry is given."""
    ref = ref.strip()
    if not has_registry(ref):
        ref = "localhost/" + ref
    last = ref.rsplit("/", 1)[-1]
    if ":" not in last and "@" not in last:
        ref += ":latest"
    return ref


# A value the gate cannot know: an ARG or ENV whose value used an unresolvable reference, or one of the
# platform ARGs the builder fills in itself. A reference to it is refused, even with a :- default.
_UNKNOWN = object()
_PLATFORM_ARGS = ("BUILDPLATFORM", "BUILDOS", "BUILDARCH", "BUILDVARIANT",
                  "TARGETPLATFORM", "TARGETOS", "TARGETARCH", "TARGETVARIANT")
# Build args both builders accept without an ARG, in every stage and for FROM (imagebuilder's
# builtinAllowedBuildArgs; buildkit's defaultArgs). A client's value for one is seen like a declared ARG's.
_PROXY_ARGS = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
               "FTP_PROXY", "ftp_proxy", "NO_PROXY", "no_proxy")
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def _subst(value, args):
    """${VAR}, ${VAR:-default}, $VAR from build args; an unresolvable reference is refused. So is any other
    expansion form (${VAR:+x}, ${VAR-x}, ${VAR?x}, a $ in a default): left as literal text it would read as a
    docker.io name while the builder expanded it. Raises Deny."""
    def one(m):
        name = m.group(1) or m.group(3)
        default = m.group(2)
        v = args.get(name)
        if v is _UNKNOWN:
            raise Deny(f"build: cannot tell which image ${{{name}}} names (its value is not known to the gate)")
        if v not in (None, ""):
            return str(v)
        if default is not None:
            return default
        raise Deny(f"build: cannot tell which image ${{{name}}} names (give it a default or a build arg)")
    out = _VAR.sub(one, value)
    if "$" in out:
        raise Deny(f"build: cannot read {value!r} (only $VAR, ${{VAR}} and ${{VAR:-default}} are understood)")
    return out


def _value(raw, scope):
    """An ARG or ENV value, expanded in its scope; _UNKNOWN when the gate cannot expand it."""
    try:
        return _subst(raw, scope)
    except Deny:
        return _UNKNOWN


def _env_pairs(rest, escape="\\"):
    """[(name, raw value)] an ENV instruction sets: `ENV a=b c=d`, or the old `ENV name value...`. Words are split
    with the file's escape character, as the builders split them."""
    words = instruction_words(rest, escape)
    if not words:
        return []
    if "=" not in words[0]:
        name, value = (_WS.split(rest.strip(), 1) + [""])[:2]
        return [(name, value.strip().strip("\"'"))]
    return [(k, v.strip("\"'")) for k, _, v in (w.partition("=") for w in words)]


# buildkit splits an instruction and its arguments on exactly these (tokenWhitespace in its parser); so does
# the gate, so `FROM<TAB>image` names the same image for both.
_WS = re.compile(r"[ \t\v\f\r]+")


# A parser directive, as buildkit reads one (frontend/dockerfile/parser/directives.go): `# name = value`,
# leading whitespace allowed, names case-insensitive. Only these three are directives; any other name is a
# comment, and like any comment it ends the directives.
_DIRECTIVE = re.compile(r"^#\s*([a-zA-Z][a-zA-Z0-9]*)\s*=\s*(.+?)\s*$")
_KNOWN_DIRECTIVES = {"syntax", "escape", "check"}


def parser_escape(lines):
    """The escape character the Containerfile sets, read the way buildkit reads it: only from the leading run
    of directive lines. The first line that is not a known directive (an instruction, an empty line, a plain
    comment, an unknown directive) ends the run, and a `# escape=` after it is a comment (reading one later
    would let a changed escape hide a FROM from the image check). A repeated escape or a value other than `\\`
    or a backtick is refused, as buildkit refuses it."""
    escape, seen = "\\", False
    for line in lines:
        m = _DIRECTIVE.match(line.lstrip(" \t"))
        if not m or m.group(1).lower() not in _KNOWN_DIRECTIVES:
            break
        if m.group(1).lower() != "escape":
            continue
        if seen:
            raise Deny("build: the Containerfile sets the escape directive twice")
        if m.group(2) not in ("\\", "`"):
            raise Deny(f"build: invalid escape directive {m.group(2)!r} (buildkit takes only \\ or a backtick)")
        escape, seen = m.group(2), True
    return escape


def dockerfile_images(text, buildargs=None):
    """[(instruction, image ref)] a Containerfile uses: FROM, COPY/ADD --from, RUN --mount=...,from=. Stage
    names, stage numbers and `scratch` are not images. ARG defaults and build args are substituted. Raises
    Deny for anything the gate cannot read the way the builders would."""
    # buildkit drops a leading byte-order mark before it parses anything; left in, it would hide a first FROM.
    text = text[1:] if text.startswith("\ufeff") else text
    # Lines end at "\n" only (buildkit's scanner; a trailing "\r" is dropped): str.splitlines would also break a
    # line at \v, \f or a lone \r, and see an instruction where buildkit sees one argument.
    lines = [ln.rstrip("\r") for ln in text.split("\n")]
    escape = parser_escape(lines)
    logical, cur, heredocs = [], "", []
    for line in lines:
        if heredocs:
            name, chomp = heredocs[0]
            if (line.lstrip("\t") if chomp else line) == name:
                heredocs.pop(0)
            continue
        # A comment line is skipped, and inside a continuation so is an empty one, as buildkit does: ending the
        # instruction there would leave the flags on the next line unchecked.
        if line.lstrip().startswith("#") or (cur and not line.strip()):
            continue
        if line.rstrip().endswith(escape):
            cur += line.rstrip()[:-1] + " "
            continue
        cur += line
        heredocs = heredoc_markers(cur, escape)
        logical.append(cur.strip())
        cur = ""
    if heredocs:
        raise Deny(f"build: unterminated heredoc {heredocs[0][0]!r}")
    if cur.strip():
        logical.append(cur.strip())
    # ARG scoping, as both builders do it: global ARGs (before the first FROM) feed FROM lines, the last one wins
    # and a build arg overrides a declared one; a build arg no ARG declares is not seen, except the eight proxy
    # args. A stage sees only the ARGs it declares and its ENV, which overrides an ARG. A bare `ARG X` takes the
    # global's value when the global has one, else keeps what the stage had. buildah also replays the ARG lines
    # of the stage it is built FROM (imagebuilder v1.2.19, setStageInheritedArgs) and buildkit does not, so a
    # stage is read under both models: a reference either cannot resolve is refused; one that differs yields both.
    user = {k: v for k, v in (buildargs or {}).items()}
    glob = {k: user.get(k, _UNKNOWN) for k in _PLATFORM_ARGS}
    glob.update({k: user[k] for k in _PROXY_ARGS if k in user})
    # One ARG or ENV line with several assignments: buildkit applies ARG words in order, imagebuilder (buildah)
    # expands every word against the state before the line; both builders expand ENV that way. So the global
    # ARGs are kept under both models too. buildah also takes a client build arg for FROM when any line of the
    # file declares that name with a bare `ARG NAME` (imagebuilder's GlobalAllowedArgs).
    globs = [glob, dict(glob)]                  # global ARGs: buildkit, buildah
    bare = {tok for line in logical if (_WS.split(line, 1) + [""])[0].upper() == "ARG"
            for tok in _WS.split((_WS.split(line, 1) + [""])[1]) if tok and "=" not in tok}
    bare_user = {k: user[k] for k in bare if k in user}
    stages, out, in_stage = set(), [], False
    models = [({}, {}), ({}, {})]               # (args, env) of the current stage: buildkit, buildah
    arg_lines = []                              # the current stage's ARG tokens, inherited ones first (buildah)
    saved = {}                                  # stage name -> (its models, its ARG tokens), for a FROM <stage>

    def declare(args, env, tok, g, expand=True, scope=None):
        """Apply one stage ARG token to one model's args; `g` is that model's global ARGs and `scope`, when
        given, the state the value is expanded in (buildah: the state before the line)."""
        k, eq, v = tok.partition("=")
        v = v.strip("\"'")
        if k in user:
            args[k] = user[k]
        elif k in _PLATFORM_ARGS:
            args[k] = _UNKNOWN
        elif eq:
            # a replayed line is not expanded again (imagebuilder passes the text to its arg dispatcher)
            args[k] = _value(v, scope if scope is not None else stage_scope(args, env)) if expand else v
        elif g.get(k) is not None:
            args[k] = g[k]
        else:
            args.setdefault(k, None)

    def stage_scope(args, env):
        return {**{k: user[k] for k in _PROXY_ARGS if k in user}, **args, **env}

    def resolve(ref):
        """The distinct images `ref` names under the two models."""
        refs = []
        for args, env in models:
            r = _subst(ref, stage_scope(args, env))
            if r not in refs:
                refs.append(r)
        return refs
    for line in logical:
        if not line:
            continue
        instr, rest = (_WS.split(line, 1) + [""])[:2]
        instr = instr.upper()
        if instr == "ARG":
            toks = [t for t in _WS.split(rest) if t]
            if not in_stage:
                before = dict(globs[1])
                for tok in toks:
                    k, eq, v = tok.partition("=")
                    v = v.strip("\"'")
                    for g, scope in ((globs[0], globs[0]), (globs[1], before)):
                        if k in user:
                            g[k] = user[k]
                        elif eq:
                            g[k] = _value(v, scope)
                        else:
                            g.setdefault(k, None)
                continue
            before = stage_scope(*models[1])
            for tok in toks:
                arg_lines.append(tok)
                declare(*models[0], tok, globs[0])
                declare(*models[1], tok, globs[1], scope=before)
        elif instr == "ENV" and in_stage:
            pairs = _env_pairs(rest, escape)
            for args, env in models:
                scope = stage_scope(args, env)
                env.update({k: _value(v, scope) for k, v in pairs})
        elif instr == "FROM":
            toks = [t for t in _WS.split(rest) if t and not t.startswith("--")]
            if not toks:
                raise Deny("build: a FROM without an image")
            refs = []
            for r in (_subst(toks[0], globs[0]), _subst(toks[0], {**bare_user, **globs[1]})):
                if r not in refs:
                    refs.append(r)
            ref = refs[0]
            parent = saved.get(ref.lower())
            for r in refs:
                if r.lower() != "scratch" and r.lower() not in stages:
                    out.append(("FROM", r))
            # the base stage's ENV carries over in both builders; buildah also replays its ARG lines
            arg_lines = list(parent[1]) if parent else []
            models = [({}, dict(parent[0][0][1]) if parent else {}),
                      ({}, dict(parent[0][1][1]) if parent else {})]
            for tok in arg_lines:
                declare(*models[1], tok, globs[1], expand=False)
            in_stage = True
            if len(toks) >= 3 and toks[1].lower() == "as":
                stages.add(toks[2].lower())
                saved[toks[2].lower()] = (models, arg_lines)
        elif instr in ("COPY", "ADD", "RUN"):
            for tok in _WS.split(rest):
                if not tok.startswith("--"):
                    break
                if tok.lower().startswith("--from="):
                    refs = [tok.split("=", 1)[1]]
                elif tok.lower().startswith("--mount="):
                    kv = {k.lower(): v for k, v in (p.split("=", 1) for p in tok[len("--mount="):].split(",")
                                                     if "=" in p)}
                    check_run_mount(kv)
                    refs = [kv["from"]] if "from" in kv else []
                else:
                    refs = []
                for raw in refs:
                    for ref in resolve(raw.strip("\"'")):
                        if ref.lower() not in stages and not ref.isdigit() and ref.lower() != "scratch":
                            out.append((instr, ref))
    return out


# buildkit's heredoc word: [fd]<<[-]name, nothing else in the word (reHeredoc in its parser).
_HEREDOC = re.compile(r"^\d*<<(-?)([^<]+)$")


def instruction_words(rest, escape="\\"):
    """An instruction's arguments split into words as buildkit's parseWords does: on whitespace; a quote
    anywhere in a word opens a span that may hold spaces and is kept in the word, quotes included; the escape
    char keeps the next char (a quote too); an unclosed quote runs to the end of the line. Not shlex: shlex
    ends a word at a closing quote, so `echo ""<<EOF` would give the gate a `<<EOF` word buildkit never sees."""
    words, word, quote, blank, i, n = [], "", "", False, 0, len(rest)
    while i < n:
        ch = rest[i]
        if not quote:
            if ch.isspace():
                if blank or word:
                    words.append(word)
                word, blank = "", False
                i += 1
                continue
            if ch in "'\"":
                quote, blank = ch, True
            elif ch == escape:
                if i + 1 == n:
                    break                              # a trailing escape is dropped
                word += ch
                i += 1
                ch = rest[i]
        else:
            if ch == quote:
                quote = ""
            elif ch == escape and quote != "'":
                if i + 1 == n:
                    break
                word += ch
                i += 1
                ch = rest[i]
        word += ch
        i += 1
    if blank or word:
        words.append(word)
    return words


def heredoc_markers(cur, escape="\\"):
    """[(terminator, chomp)] of the heredocs one RUN, COPY or ADD instruction opens, found the way buildkit finds
    them: among the instruction's words (quotes kept), a word is a heredoc marker only when the whole word is
    `[fd]<<[-]name`; the name is then unquoted and must be one word. So `echo "<<EOF"` opens none, `<<EOF.1`
    opens one closed by `EOF.1`, and `<<"EOF"` by `EOF`. A marker the gate cannot read is refused rather than
    guessed at: the two parsers must agree on which lines are instructions."""
    instr, rest = (_WS.split(cur.strip(), 1) + [""])[:2]
    if instr.upper() not in ("RUN", "COPY", "ADD") or not rest:
        return []
    out = []
    for word in instruction_words(rest, escape):
        m = _HEREDOC.match(word)
        if not m:
            continue
        try:
            names = shlex.split(m.group(2))
        except ValueError as e:
            raise Deny(f"build: cannot read heredoc marker {word!r} ({e})")
        if len(names) != 1:
            raise Deny(f"build: heredoc marker {word!r} names more than one word")
        out.append((names[0], m.group(1) == "-"))
    return out


def check_run_mount(kv):
    """RUN --mount options the gate checks itself rather than leaving to buildah: a
    `source=` that is absolute or climbs with `..`, for a bind from the context or for a cache, and
    `bind-propagation=` / `relabel=` are refused. Builds run as the host user, so a buildah path bug there
    would reach the whole home directory, not just the project."""
    kind = (kv.get("type") or "bind").lower()
    src = kv.get("source") or kv.get("src") or ""
    if kind in ("bind", "cache") and src and not (kind == "bind" and kv.get("from")):
        parts = src.replace("\\", "/").split("/")
        if src.startswith("/") or ".." in parts:
            raise Deny(f"build: RUN --mount type={kind} source={src} is not allowed (absolute or '..'); "
                       "use a path inside the build context")
    for k in ("bind-propagation", "relabel"):
        if k in kv:
            raise Deny(f"build: RUN --mount {k}= is not allowed")


def normalize_ref(ref):
    """A short image name becomes a docker.io name (docker.io/library/x for official images)."""
    ref = ref.strip()
    if ref.startswith("docker://"):
        ref = ref[len("docker://"):]
    if has_registry(ref):
        return ref
    return f"docker.io/{ref}" if "/" in ref else f"docker.io/library/{ref}"
