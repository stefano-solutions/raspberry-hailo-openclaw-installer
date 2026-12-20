#!/usr/bin/env bash
#===============================================================================
# Claude Remote Control für dieses Projekt in einer tmux-Sitzung, als Autostart.
#
#   deploy/remote-control.sh          tmux-Sitzung "xgelo" starten (falls sie fehlt)
#   deploy/remote-control.sh --loop   (läuft in der Sitzung) claude remote-control,
#                                     nach jedem Ende nach 30 s neu
#
# Die Sitzung läuft auf einem eigenen tmux-Server (Socket "xgelo"), damit sie
# unabhängig von anderen tmux-Sitzungen auf dem Rechner ist:
#   tmux -L xgelo attach -t xgelo
# Gestartet wird sie vom systemd-User-Dienst deploy/xgelo-remote.service.
#===============================================================================
set -uo pipefail

# systemd --user startet mit einem knappen PATH; claude liegt meist in ~/.npm-global/bin
export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
PROJECT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SOCKET=xgelo
SESSION=xgelo
LOG="$PROJECT/data/remote-control.log"
mkdir -p "$(dirname "$LOG")"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

if [[ "${1:-}" == "--loop" ]]; then
    cd "$PROJECT" || exit 1
    while true; do
        log "start: claude remote-control in $PROJECT"
        claude remote-control
        log "claude remote-control beendet (Code $?) – Neustart in 30 s"
        sleep 30
    done
fi

if tmux -L "$SOCKET" has-session -t "$SESSION" 2>/dev/null; then
    log "Sitzung $SESSION läuft bereits"
    exit 0
fi
log "starte tmux-Sitzung $SESSION (Socket $SOCKET)"
exec tmux -L "$SOCKET" new-session -d -s "$SESSION" -c "$PROJECT" "$PROJECT/xg-elo/deploy/remote-control.sh" --loop
