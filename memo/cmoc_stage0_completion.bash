# ~/bin/cmoc-stage0 の転送先は cmoc なので、補完プローブには _CMOC_COMPLETE を使う。
_cmoc_stage0_completion() {
    local IFS=$'\n' candidates
    COMPREPLY=()
    candidates=$(env COMP_WORDS="${COMP_WORDS[*]}" COMP_CWORD="$COMP_CWORD" \
        _CMOC_COMPLETE=complete_bash cmoc-stage0) || return
    if [[ -n $candidates ]]; then
        mapfile -t COMPREPLY <<< "$candidates"
    fi
}

complete -o default -F _cmoc_stage0_completion cmoc-stage0
