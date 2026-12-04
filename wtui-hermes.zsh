# Interactive zsh entry point for Terminal and IDE terminals.
function hermes {
  case ${1-} in
    chat) shift; "$HOME/dev/agent-harness/hermes" "$@" ;;
    --version|-V) command hermes "$@" ;;
    ''|-*) "$HOME/dev/agent-harness/hermes" "$@" ;;
    *) command hermes "$@" ;;
  esac
}

# An explicit install also enables the function in the current shell.
if [[ ${1-} == --install ]]; then
  () {
    local rc="${ZDOTDIR:-$HOME}/.zshrc"
    local loader='source "$HOME/dev/agent-harness/wtui-hermes.zsh"'
    local backup
    if [[ -f "$rc" ]]; then
      command grep -Fqx -- "$loader" "$rc" && return 0
      backup=$(command mktemp "${rc}.bak.XXXXXX") || return 1
      command cp -p "$rc" "$backup" || return 1
    fi
    printf '\n%s\n' "$loader" >> "$rc"
  }
fi
