#!/usr/bin/env bash
#
# Agent tools: two aids every run can call from its shell, when AGENT_TOOLS (autoloop.env) names them.
#   web-guidance  the web platform guides of https://github.com/GoogleChrome/modern-web-guidance-src
#                 (npm modern-web-guidance), searched on this machine: `modern-web-guidance search|retrieve`.
#   graphify      a graph of the repository's code from https://github.com/Graphify-Labs/graphify
#                 (PyPI graphifyy), built before every run: `graphify query|explain|path|affected`.
# Each is installed once per version under AGENT_TOOLS_DIR, outside the repository, at the version the
# settings pin. A run reaches it through a shim in log/agent-tools/bin that passes only the commands
# that read: neither tool's installer runs, so nothing is written into the project (no CLAUDE.md
# section, no hook, no skill directory), the guides' usage telemetry is off, and the graph lives in
# log/agent-tools/graph. The paragraph a run gets tells it to ask the tools first, and every call
# through a shim leaves a line in log/agent-tools-calls.log, so whether the runs use them can be read.
# A tool that cannot be installed or built is left out of the runs and the
# loop goes on without it.
#
# Part of the autoloop core: kickoff.sh sources this file from its own checkout (lib/agent_tools.sh)
# after the settings; log and notify are kickoff.sh's. Not a program of its own.

# The tools that are installed and usable, set by agent_tools_setup.
AGENT_TOOLS_READY=""

#######################################
# Whether a tool is named in a list of words.
# Arguments:
#   The tool name, the list.
#######################################
agent_tool_in() {
  [[ " $2 " == *" $1 "* ]]
}

#######################################
# Install one tool unless its directory carries the mark of a finished install. Two loops on one
# host share AGENT_TOOLS_DIR, so the install holds a lock where flock exists.
# Arguments:
#   The directory to install into, the function that installs into it.
# Returns:
#   0 installed (now or earlier), 1 the install failed (its output is in the agent tools log).
#######################################
agent_tool_install() {
  local dir="$1" installer="$2"
  [[ -f "${dir}/.installed" ]] && return 0
  mkdir -p "${AGENT_TOOLS_DIR}"
  (
    if command -v flock >/dev/null 2>&1; then
      exec 9> "${dir}.lock"
      flock -w 900 9 || exit 1
    fi
    [[ -f "${dir}/.installed" ]] && exit 0
    rm -rf "${dir}"
    mkdir -p "${dir}"
    "${installer}" "${dir}" && touch "${dir}/.installed"
  ) >> "${AGENT_TOOLS_LOG}" 2>&1
}

#######################################
# Install the guides: the npm package unpacked, nothing else (it has no dependencies).
# Arguments:
#   The directory to install into.
#######################################
install_web_guidance() {
  local dir="$1" tarball
  command -v npm >/dev/null 2>&1 || { echo "web-guidance: npm is not on the PATH"; return 1; }
  node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 22 ? 0 : 1)' \
    || { echo "web-guidance: needs Node.js 22 or newer on the PATH"; return 1; }
  tarball="$(cd "${dir}" && npm pack --silent "modern-web-guidance@${WEB_GUIDANCE_VERSION}" | tail -n 1)" || return 1
  tar -xzf "${dir}/${tarball}" -C "${dir}" || return 1
  rm -f "${dir}/${tarball}"
  [[ -f "${dir}/package/skills/modern-web-guidance/modern-web.mjs" ]]
}

#######################################
# Install graphify into a virtual environment of its own, with the SQL grammar.
# Arguments:
#   The directory to install into.
#######################################
install_graphify() {
  local dir="$1"
  python3 -m venv "${dir}/venv" || return 1
  "${dir}/venv/bin/pip" install --quiet --disable-pip-version-check "graphifyy[sql]==${GRAPHIFY_VERSION}" || return 1
  [[ -x "${dir}/venv/bin/graphify" ]]
}

#######################################
# Write a shim: a command of the tool's own name that passes the listed subcommands and refuses the rest.
# Arguments:
#   The command name, the subcommands it passes (words), the line that runs the tool with "$@".
#######################################
agent_tool_shim() {
  local name="$1" allowed="$2" run="$3"
  cat > "${AGENT_TOOLS_BIN}/${name}" <<EOF
#!/usr/bin/env bash
# Written by the autoloop core (lib/agent_tools.sh) when the loop starts; do not edit.
case " ${allowed} " in
  *" \${1:-} "*) ;;
  *) echo "${name}: in this loop only these commands run: ${allowed}" >&2; exit 2 ;;
esac
echo "\$(date -u +%Y-%m-%dT%H:%M:%SZ) ${name} \$*" >> '${AGENT_TOOLS_CALLS}' 2>/dev/null || true
${run}
EOF
  chmod +x "${AGENT_TOOLS_BIN}/${name}"
}

#######################################
# Install the tools AGENT_TOOLS names and write their shims. Called once when the loop starts; a
# tool that fails is logged, told to the owner and left out.
#######################################
agent_tools_setup() {
  AGENT_TOOLS_READY=""
  [[ -n "${AGENT_TOOLS}" ]] || return 0
  local dir failed=""
  rm -rf "${AGENT_TOOLS_BIN}"
  mkdir -p "${AGENT_TOOLS_BIN}"
  if agent_tool_in web-guidance "${AGENT_TOOLS}"; then
    dir="${AGENT_TOOLS_DIR}/modern-web-guidance-${WEB_GUIDANCE_VERSION}"
    if agent_tool_install "${dir}" install_web_guidance; then
      agent_tool_shim modern-web-guidance "search retrieve list legacy-scan" \
        "DISABLE_TELEMETRY=1 exec node '${dir}/package/skills/modern-web-guidance/modern-web.mjs' \"\$@\""
      AGENT_TOOLS_READY+=" web-guidance"
    else
      failed+=" web-guidance"
    fi
  fi
  if agent_tool_in graphify "${AGENT_TOOLS}"; then
    dir="${AGENT_TOOLS_DIR}/graphify-${GRAPHIFY_VERSION}"
    if agent_tool_install "${dir}" install_graphify; then
      # Every command the shim passes reads the graph; it is named unless the call names one.
      agent_tool_shim graphify "query explain path affected god-nodes" \
        "case \" \$* \" in *\" --graph \"*) exec '${dir}/venv/bin/graphify' \"\$@\" ;; esac
exec '${dir}/venv/bin/graphify' \"\$@\" --graph '${AGENT_GRAPH_DIR}/graphify-out/graph.json'"
      AGENT_TOOLS_READY+=" graphify"
    else
      failed+=" graphify"
    fi
  fi
  AGENT_TOOLS_READY="${AGENT_TOOLS_READY# }"
  log "agent tools: ready: ${AGENT_TOOLS_READY:-none}"
  if [[ -n "${failed}" ]]; then
    log "agent tools: could not install:${failed}; the runs go on without (${AGENT_TOOLS_LOG})"
    notify "autoloop: agent tool(s)${failed} could not be installed; the runs go on without. See ${AGENT_TOOLS_LOG##*/} in the loop's log directory."
  fi
}

#######################################
# Bring the code graph up to date with the working tree: files that did not change come from its
# cache; an update that fails is followed by one build from nothing. Code only (tree-sitter, no model,
# no network); the graph is written under log/, never
# into the repository.
# Returns:
#   0 the graph is there and current, 1 it could not be built (this run goes without it).
#######################################
agent_graph_refresh() {
  local rc=0
  mkdir -p "${AGENT_GRAPH_DIR}"
  agent_graph_extract || rc=$?
  if (( rc != 0 && rc != 124 )) && [[ -d "${AGENT_GRAPH_DIR}/graphify-out" ]]; then
    # graphify does not replace a graph by a smaller one when a file gave it nothing, which is what
    # removed code looks like: the old graph goes and the build starts from nothing.
    echo "the update of the graph failed (rc ${rc}); building it from nothing" >> "${AGENT_TOOLS_LOG}"
    rm -rf "${AGENT_GRAPH_DIR}/graphify-out"
    rc=0
    agent_graph_extract || rc=$?
  fi
  if (( rc != 0 )) || [[ ! -s "${AGENT_GRAPH_DIR}/graphify-out/graph.json" ]]; then
    log "agent tools: the code graph could not be built (rc ${rc}); this run goes without it (${AGENT_TOOLS_LOG})"
    return 1
  fi
}

#######################################
# One build of the code graph from the working tree, within AGENT_GRAPH_TIMEOUT_S where timeout exists.
# Returns:
#   graphify's exit status; 124 when the time ran out.
#######################################
agent_graph_extract() {
  local graphify="${AGENT_TOOLS_DIR}/graphify-${GRAPHIFY_VERSION}/venv/bin/graphify"
  local -a run=("${graphify}" extract "${REPO_ROOT}" --code-only --out "${AGENT_GRAPH_DIR}")
  if command -v timeout >/dev/null 2>&1; then
    run=(timeout "${AGENT_GRAPH_TIMEOUT_S}" "${run[@]}")
  fi
  "${run[@]}" >> "${AGENT_TOOLS_LOG}" 2>&1
}

#######################################
# The arguments one claude invocation gets for the tools that are ready: the permission to call
# them and a paragraph that says what each is for. Refreshes the code graph first.
# Outputs:
#   Sets the array AGENT_TOOL_ARGS (empty when no tool is ready).
#######################################
agent_tools_args() {
  # shellcheck disable=SC2034  # read by invoke in kickoff.sh
  AGENT_TOOL_ARGS=()
  local allowed="" text=""
  if agent_tool_in web-guidance "${AGENT_TOOLS_READY}"; then
    allowed+=",Bash(modern-web-guidance *)"
    text+="Web platform guides (Modern Web Guidance ${WEB_GUIDANCE_VERSION}) are installed on this machine, and a run \
that touches a screen uses them. Before you write, change or plan the HTML, CSS or client-side JavaScript of a screen \
(a dialog, popover, form, table, layout, animation, accessibility, loading performance), run \`modern-web-guidance \
search \"<2 to 5 English words naming one UI pattern or platform feature>\"\`, then \`modern-web-guidance retrieve \
\"<id>[,<id>]\"\` for the entries that fit, and hold the work against them: a run that writes follows them, a run that \
plans names the guide ids in the task's brief, a run that verifies retrieves the guides of what changed and reopens \
the task on a departure the project's documents do not ask for. Where a guide and the project's documents differ, \
the documents hold. Say in your result which guide ids you used. Not for backend, test, build or infrastructure work. \
Call the command as written here, never through npx.

"
  fi
  if agent_tool_in graphify "${AGENT_TOOLS_READY}" && agent_graph_refresh; then
    allowed+=",Bash(graphify *)"
    text+="A graph of this repository's code (files, classes, functions, imports, calls; built from the working tree \
as this run started) is on this machine. Ask it first: before your first grep, find or glob for where something is \
defined, used or called, run \`graphify query \"<question>\"\` or \`graphify explain \"<name>\"\`; before you change \
or verify a change to a function, class or module, run \`graphify affected \"<name>\"\` and look at what it reaches; \
\`graphify path \"<A>\" \"<B>\"\` shows how two things connect and \`graphify god-nodes\` the most connected ones. \
Search by hand for what the graph did not answer. It names files and lines: read them before you rely on an answer. \
It does not see what this run edits, and the project's Markdown documents are not in it.

"
  fi
  [[ -n "${allowed}" ]] || return 0
  # shellcheck disable=SC2034  # read by invoke in kickoff.sh
  AGENT_TOOL_ARGS=(--allowedTools "${allowed#,}" --append-system-prompt "${text%$'\n\n'}")
}
