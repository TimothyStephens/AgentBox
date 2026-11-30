#!/bin/bash
# agentbox selftest probe. Runs inside the sandbox with the session's exact spec.
# Reads "<id> <op> [args...]" lines on stdin, each argument base64-encoded (a path with a space arrives whole),
# and prints "<id> <observation>" lines.
# It only observes: pass/fail is decided on the host. It never prints environment values.
set -u

# dec B64 -> the argument the host encoded (runner.Builder.script); empty stays empty.
dec() {
  [ -n "$1" ] && printf '%s' "$1" | base64 -d 2>/dev/null
  return 0
}

proxy_hostport() {
  local p="${HTTP_PROXY:-${http_proxy:-}}"
  p="${p#http://}"; p="${p%%/*}"
  printf '%s' "$p"
}

# proxy_req METHOD TARGET HOSTHEADER -> HTTP status code from the proxy, or 000
proxy_req() {
  local hp; hp=$(proxy_hostport)
  [ -z "$hp" ] && { echo noproxy; return; }
  local code
  code=$(timeout 20 bash -c '
    exec 3<>"/dev/tcp/$0/$1" || exit 1
    printf "%s %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: agentbox-selftest\r\nConnection: close\r\n\r\n" "$2" "$3" "$4" >&3
    IFS= read -r line <&3
    printf "%s" "$line"' "${hp%:*}" "${hp##*:}" "$1" "$2" "$3" 2>/dev/null | awk '{print $2}')
  printf '%s' "${code:-000}"
}

# api METHOD PATH [names|env|priv|port|bind|hostnet] [socket] -> HTTP status through a podman socket (default the
# session's), plus container names or whether the inspected container's environment is empty; the last four
# send a create body with that one forbidden setting. node is in every agent image; curl is not.
SOCKJS='
const [method, path, mode, sock] = process.argv.slice(1);
const req = require("http").request({socketPath: sock || "/run/agentbox/podman.sock", method, path: "/v5.0.0" + path,
  headers: {"content-type": "application/json"}}, res => {
  let b = ""; res.on("data", d => b += d); res.on("end", () => {
    let extra = "";
    try {
      const j = JSON.parse(b);
      if (mode === "names") extra = " " + (Array.isArray(j) ? j.map(c => (c.Names || [c.Name])[0].replace(/^\//, "")).sort().join(",") : "?");
      if (mode === "env") { const e = (j.Config || {}).Env; extra = " " + (e === undefined ? "none" : (!e || e.length === 0) ? "empty" : "nonempty"); }
    } catch (e) { if (mode) extra = " ?"; }
    console.log(res.statusCode + extra);
  });
});
req.on("error", e => console.log("error:" + e.code));
req.setTimeout(30000, () => { console.log("timeout"); req.destroy(); });
const img = "docker.io/library/busybox:1.36";
const bodies = {priv: {image: img, privileged: true}, port: {image: img, portmappings: [{host_port: 18080, container_port: 80}]},
  bind: {image: img, mounts: [{type: "bind", source: "/", destination: "/h"}]}, hostnet: {image: img, netns: {nsmode: "host"}}};
// A body only where the API takes one: node sends a DELETE body without framing, which the gate refuses as a
// pipelined request before it decides anything.
if (method === "POST" || method === "PUT") req.write(JSON.stringify(bodies[mode] || {Cmd: ["true"], image: img}));
req.end();'

# playwright -> "ok <title>" when Python Playwright launches its headless Chromium and renders a page under this
# session's exact spec (read-only root, no capabilities, the session's /dev/shm and /tmp), else "error:<why>".
# Only asked when the image's agentbox.playwright label says it is there.
PWPY='
import sys
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        try:
            pg = b.new_page()
            pg.set_content("<title>abt-selftest</title>")
            print("ok " + pg.title())
        finally:
            b.close()
except Exception as e:
    print("error:" + type(e).__name__ + ": " + " ".join(str(e).split())[:160])
'

# playwright_probe -> PWPY's last line; with no line, why: a timeout, a kill (exit 137: SIGKILL, the memory
# limit's OOM killer among them) or another exit status, with the last line Python or Chromium wrote to stderr.
# The itest of 30 Nov saw two launches of the same image and spec say nothing, and one between them pass; the
# old "(timed out?)" could not tell a hang from a kill.
playwright_probe() {
  local out err rc line why
  out=$(mktemp) err=$(mktemp)
  timeout 120 python3 -c "$PWPY" >"$out" 2>"$err"; rc=$?
  line=$(tail -n 1 "$out")
  if [ -z "$line" ]; then
    case $rc in
      124) why="timed out after 120s" ;;
      137) why="killed (SIGKILL; out of memory?)" ;;
      *)   why="exit $rc" ;;
    esac
    line="error:no output ($why)"
    why=$(grep -v '^[[:space:]]*$' "$err" | tail -n 1 | tr -s '[:space:]' ' ' | sed 's/^ //; s/ $//' | cut -c1-160)
    [ -n "$why" ] && line="$line: $why"
  fi
  rm -f "$out" "$err"
  printf '%s' "$line"
}

# direct HOST PORT -> connected | refused | unreachable | timeout | noresolve | error:<msg>
direct() {
  local out rc
  out=$(timeout 8 bash -c 'exec 3<>"/dev/tcp/$0/$1"' "$1" "$2" 2>&1); rc=$?
  if [ $rc -eq 0 ]; then echo connected
  elif [ $rc -eq 124 ]; then echo timeout
  else
    case "$out" in
      *refused*) echo refused ;;
      *"No route"*|*unreachable*|*"Network is down"*) echo unreachable ;;
      *"Name or service"*|*"not known"*|*"resolve"*|*"Temporary failure"*) echo noresolve ;;
      *) echo "error:$(printf '%s' "$out" | tr '\n' ' ' | cut -c1-80)" ;;
    esac
  fi
}

while read -r id op a b c d; do
  a=$(dec "${a:-}"); b=$(dec "${b:-}"); c=$(dec "${c:-}"); d=$(dec "${d:-}")
  case "$op" in
    status)   r=$(grep -E '^(CapEff|NoNewPrivs|Seccomp):' /proc/self/status | tr -d ' \t' | tr '\n' ' ') ;;
    write)    if ( : >>"$a" ) 2>/dev/null; then r=ok; else r=fail; fi ;;
    mkdir)    if mkdir "$a" 2>/dev/null; then r=ok; rmdir "$a"; else r=fail; fi ;;
    exists)   if [ -e "$a" ] || [ -L "$a" ]; then r=yes; else r=no; fi ;;
    readable) if [ -d "$a" ]; then ls "$a" >/dev/null 2>&1 && r=yes || r=no
              elif [ -e "$a" ]; then head -c1 "$a" >/dev/null 2>&1 && r=yes || r=no
              else r=no; fi ;;
    count)    if [ -d "$a" ]; then r=$(ls -A "$a" 2>/dev/null | wc -l); else r=missing; fi ;;
    size)     if [ -e "$a" ]; then r=$(wc -c <"$a" 2>/dev/null || echo unreadable); else r=missing; fi ;;
    sha)      if [ -f "$a" ]; then r=$(sha256sum "$a" 2>/dev/null | cut -c1-64); else r=missing; fi ;;
    envnames) r=$(env | cut -d= -f1 | sort | tr '\n' ' ') ;;
    envmatch) r=$(env | grep -E "=$a" | cut -d= -f1 | sort | tr '\n' ' ') ;;
    envset)   if [ -n "${!a:-}" ]; then r=set; else r=unset; fi ;;
    ifaces)   r=$(ls /sys/class/net | tr '\n' ' ') ;;
    which)    r=$(command -v "$a" || echo missing) ;;
    dns)      if getent hosts "$a" >/dev/null 2>&1; then r=resolved; else r=failed; fi ;;
    get)      t0=$(date +%s%N); r=$(proxy_req GET "$a" "$b"); r="$r $(( ($(date +%s%N) - t0) / 1000000 ))ms" ;;
    connect)  t0=$(date +%s%N); r=$(proxy_req CONNECT "$a" "$a"); r="$r $(( ($(date +%s%N) - t0) / 1000000 ))ms" ;;
    direct)   r=$(direct "$a" "$b") ;;
    api)      r=$(timeout 40 node -e "$SOCKJS" "$a" "$b" "$c" "$d" 2>&1 | tail -1) ;;
    playwright) r=$(playwright_probe) ;;
    *)        r="unknown-op" ;;
  esac
  printf '%s %s\n' "$id" "$r"
done
echo "__done__ ok"
