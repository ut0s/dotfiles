# User specific aliases
alias mv="mv -iv" # interactive
alias scp="scp -Cpr" # compress, preserve

if command -q trash-put
    alias rm="trash-put"
else
    alias rm="rm -iv" # interactive
end

# some more ls aliases
switch (uname)
    case Darwin
        alias cp="cp -iv" # interactive, preserve timestamp

        if command -q gls
            alias ll="gls -alFh --color=auto"
            alias la="gls -Ah --color=auto"
            alias l="gls -CFh --color=auto"
            alias sl="gls -CFh --color=auto"
        else
            alias ll="ls -alFGh"
            alias la="ls -AGh"
            alias l="ls -CFGh"
            alias sl="ls -CFGh"
        end

        abbr -a google-chrome "open /Applications/Google\\ Chrome.app"
    case '*'
        alias cp="cp -iv --preserve=timestamps" # interactive, preserve timestamp

        alias ll="ls -alFh --color=auto"
        alias la="ls -Ah --color=auto"
        alias l="ls -CFh --color=auto"
        alias sl="ls -CFh --color=auto"

        # some more aliases
        alias install="sudo apt install"
        alias reinstall="sudo apt-get install --reinstall"
        alias finstall="sudo apt -f install"
        alias update="sudo apt update"
        # alias upgrade="sudo apt dist-upgrade"
        # alias dupgrade="sudo apt update && sudo apt dist-upgrade"
        alias remove="sudo apt-get remove"
        alias autoremove="sudo apt-get autoremove"
        alias purge="sudo apt-get remove --purge"
        alias search="apt-cache search"
        alias clean="sudo apt-get clean"
        alias autoclean="sudo apt-get autoclean"

        alias xclip="xclip -selection CLIPBOARD"
end

# color output
alias less="less -R"
if command -q bat
    alias cat="bat"
end

# move abbreviations
abbr -a .. "cd .."
abbr -a ... "cd ../.."
abbr -a .... "cd ../../.."
abbr -a cd- "cd -"

# grep color
alias grep="grep --color"

# clear
abbr -a c clear

# Disk size
switch (uname)
    case Darwin
        alias df="df -h"
    case '*'
        alias df="df -hT"
end

# git
abbr -a g git
abbr -a gs "git status"
abbr -a gis "git status"
abbr -a gits "git status"
abbr -a pull "git pull"
abbr -a push "git push"

function cdr --description "Change directory to the git repository root"
    builtin cd (git rev-parse --show-toplevel)
end

function cdrr --description "Change directory to the git common directory root"
    builtin cd (git rev-parse --git-common-dir)/..
end

function dots --description "Change directory to ~/dotfiles"
    builtin cd ~/dotfiles
end

function dotfiles --description "Change directory to ~/dotfiles"
    builtin cd ~/dotfiles
end

alias ttmux="TERM=xterm-256color tmux new-session -A -s Default"

function rng --description "Open ranger and change to the selected directory"
    set -l lastdir_file "$HOME/.rangerdir"
    command ranger --choosedir="$lastdir_file" $argv

    if test -f "$lastdir_file"
        set -l lastdir (string trim -- (cat "$lastdir_file"))
        if test -n "$lastdir"
            builtin cd "$lastdir"
        end
    end
end

function nnn --wraps nnn --description "Open nnn with preview enabled"
    set -lx NNN_PLUG "p:preview-tui"
    set -lx NNN_PREVIEWIMGPROG "chafa --format=symbols"
    set -lx NNN_SPLIT v
    set -lx NNN_SPLITSIZE 40
    set -lx EDITOR emacs
    set -lx VISUAL emacs

    command nnn -a -eE -P p -s default -S $argv
end

abbr -a yarn pnpm
abbr -a npm pnpm

# mise
alias m="mise"
alias mr="mise run"
alias mrc="mise run g:commit"
alias mrc:push="mise run g:commit:push"
alias mru:minor="mise run g:upgrade:minor"
alias mru:major="mise run g:upgrade:major"
alias mt="mise tmux"

function _mr_run --description "Run task via mise or nr"
    set -l task $argv[1]
    set -l rest $argv[2..-1]
    if command -q mise; and mise task info $task >/dev/null 2>&1
        mise run $task $rest
    else
        nr $task $rest
    end
end

function mrd --description "Run dev task via mise or nr"
    _mr_run dev $argv
end

function _mr_has_npm_script --description "Check if nearest package.json defines the given script"
    set -l script $argv[1]
    python3 -c '
import json, os, sys
target = sys.argv[1]
d = os.getcwd()
while True:
    p = os.path.join(d, "package.json")
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            sys.exit(0 if target in data.get("scripts", {}) else 1)
        except Exception:
            sys.exit(1)
    nd = os.path.dirname(d)
    if nd == d:
        sys.exit(1)
    d = nd
' "$script" 2>/dev/null
end

function mrd:open --description "Run dev:open task via mise or nr, falling back to dev --open"
    if command -q mise; and mise task info dev:open >/dev/null 2>&1
        mise run dev:open $argv
    else if _mr_has_npm_script dev:open
        nr dev:open $argv
    else
        _mr_run dev --open $argv
    end
end

# codex
alias cdx="codex"
alias cdxa="codex app"

# emacs
function emacs
    if not set -q argv[1]
        command emacs .
    else
        command emacs $argv
    end
end

# emacsclient
function e
    if not set -q argv[1]
        emacs .
    else
        emacs $argv
    end
end

function eg --description "Open Magit status in the current directory"
    set -lx EG_MAGIT_DIR (pwd)
    command emacs --chdir "$EG_MAGIT_DIR" --eval '(progn (setq magit-display-buffer-function (quote magit-display-buffer-fullframe-status-v1)) (magit-status (getenv "EG_MAGIT_DIR")))'
end
