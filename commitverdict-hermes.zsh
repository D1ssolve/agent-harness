# Interactive zsh entry point for Terminal and IDE terminals.
typeset -g COMMITVERDICT_ROOT="${${(%):-%x}:A:h}"
function hermes {
  case ${1-} in
    chat) shift; "$COMMITVERDICT_ROOT/hermes" "$@" ;;
    --version|-V) command hermes "$@" ;;
    ''|-*) "$COMMITVERDICT_ROOT/hermes" "$@" ;;
    *) command hermes "$@" ;;
  esac
}

# An explicit install also enables the function in the current shell.
if [[ ${1-} == --install ]]; then
  () {
    local rc="${ZDOTDIR:-$HOME}/.zshrc"
    local loader="source ${(q)COMMITVERDICT_ROOT}/commitverdict-hermes.zsh"
    local backup
    if [[ -f "$rc" ]]; then
      command grep -Fqx -- "$loader" "$rc" && return 0
      backup=$(command mktemp "${rc}.bak.XXXXXX") || return 1
      command cp -p "$rc" "$backup" || return 1
    fi
    printf '\n%s\n' "$loader" >> "$rc"
  }
fi
