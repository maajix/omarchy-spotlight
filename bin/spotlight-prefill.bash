#!/bin/bash
# Loaded via `bash --rcfile` by Spotlight's "Open in terminal". $1 names a
# private file written by `spotlight-helper write-prefill`; the command in it
# goes on the prompt, unexecuted, so it can still be edited. The command is
# not passed directly because the terminal keeps its argv for its lifetime,
# where other local accounts could read it.
#
# Readline has no "prefill" hook, so the terminal is asked for a Device Status
# Report; its reply (ESC[0n) arrives as keyboard input at the first prompt and
# the binding on that sequence moves the command onto the line.
# ponytail: bash only; zsh (print -z) and fish (commandline) when asked for.
[[ -f ~/.bashrc ]] && source ~/.bashrc
prefill_file=$1
shift
if [[ -n $XDG_RUNTIME_DIR && ${prefill_file%/*} == "$XDG_RUNTIME_DIR/omarchy-spotlight"
      && ${prefill_file##*/} == prefill-* && -f $prefill_file && ! -L $prefill_file && -O $prefill_file ]]; then
  SPOTLIGHT_PREFILL=$(<"$prefill_file")
  rm -f -- "$prefill_file"
  bind -x '"\e[0n": READLINE_LINE=$SPOTLIGHT_PREFILL; READLINE_POINT=${#READLINE_LINE}; unset SPOTLIGHT_PREFILL; bind -r "\e[0n"'
  printf '\e[5n'
fi
unset prefill_file
