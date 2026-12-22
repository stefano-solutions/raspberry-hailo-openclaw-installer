#!/usr/bin/env bash
#===============================================================================
# Claude Remote Control für dieses Projekt in einer tmux-Sitzung, als Autostart.
#
#   deploy/remote-control.sh          tmux-Sitzung "xgelo" starten (falls sie fehlt)
#   deploy/remote-control.sh --loop   (läuft in der Sitzung) Remote Control, nach
#                                     jedem Ende nach 30 s neu
#   deploy/remote-control.sh --merken <session_…> <uuid>
#                                     diesen Chat nach jedem Start zurückholen
#   deploy/remote-control.sh --neu    gemerkten Chat vergessen; ab dem nächsten
#                                     Start beginnt wieder ein neuer Chat
#
# Der gemerkte Chat steht in data/remote-chat (CHAT_ID: Kennung aus der Adresse
# claude.ai/code/…, CHAT_UUID: Name der Datei in ~/.claude/projects/…). Stufen:
#   1. claude remote-control --session-id: derselbe Chat unter derselben Adresse.
#      Claude hebt ihn dafür nur etwa 4 Stunden nach dem Ausfall auf.
#   2. claude --resume --remote-control: der ganze Verlauf von der eigenen Platte,
#      ohne Zeitgrenze; in der App erscheint er einmalig als neuer Eintrag.
#   3. claude remote-control: neuer Chat, nur wenn 1 und 2 nicht gehen.
# Eine Stufe gilt erst nach drei schnellen Fehlstarts mit erreichbarem Netz als
# gescheitert: Direkt nach dem Booten fehlen oft noch Netz und richtige Uhrzeit.
#
# Die Sitzung läuft auf einem eigenen tmux-Server (Socket "xgelo"), damit sie
# unabhängig von anderen tmux-Sitzungen auf dem Rechner ist:
#   tmux -L xgelo attach -t xgelo
# Gestartet wird sie vom systemd-User-Dienst deploy/xgelo-remote.service.
#===============================================================================
set -uo pipefail

# systemd --user startet mit einem knappen PATH; claude liegt meist in ~/.npm-global/bin
export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
# XGELO_RC_DIR und XGELO_RC_SOCKET: nur zum Ausprobieren mit einem anderen Ordner
PROJECT="${XGELO_RC_DIR:-$(cd "$(dirname "$SCRIPT")/../.." && pwd)}"
SOCKET="${XGELO_RC_SOCKET:-xgelo}"
SESSION=xgelo
LOG="$PROJECT/data/remote-control.log"
CHAT_FILE="$PROJECT/data/remote-chat"
FAST=60          # Sekunden: ein früheres Ende gilt als Fehlstart
TRIES=3          # Fehlstarts, bis die nächste Stufe drankommt
mkdir -p "$(dirname "$LOG")"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

save_chat() {    # erst daneben schreiben: ein Stromausfall lässt keine halbe Datei zurück
    printf 'CHAT_ID=%s\nCHAT_UUID=%s\n' "$1" "$2" > "$CHAT_FILE.tmp" && sync "$CHAT_FILE.tmp" \
        && mv "$CHAT_FILE.tmp" "$CHAT_FILE"
}

load_chat() {    # nur lesen, nicht ausführen; Ungültiges zählt als leer
    CHAT_ID=$(sed -n 's/^CHAT_ID=\(session_[A-Za-z0-9]*\)$/\1/p' "$CHAT_FILE" 2>/dev/null)
    CHAT_UUID=$(sed -n 's/^CHAT_UUID=\([0-9a-f-]\{36\}\)$/\1/p' "$CHAT_FILE" 2>/dev/null)
}

online() { curl -s -o /dev/null -m 10 https://api.anthropic.com/; }

confirm_resume() {   # bei langen Chats fragt claude nach; vorausgewählt ist "1. Resume"
    local i
    for (( i = 0; i < 60; i++ )); do
        sleep 2
        if tmux -L "$SOCKET" capture-pane -p -t "$SESSION" 2>/dev/null | grep -q '❯ 1\. Resume'; then
            tmux -L "$SOCKET" send-keys -t "$SESSION" Enter
            log "Rückfrage zum Fortsetzen bestätigt"
            return
        fi
    done
}

case "${1:-}" in
--merken)
    if ! [[ "${2:-}" =~ ^session_[A-Za-z0-9]+$ && "${3:-}" =~ ^[0-9a-f-]{36}$ ]]; then
        echo "Aufruf: $0 --merken session_… <uuid>" >&2; exit 2
    fi
    save_chat "$2" "$3" && log "gemerkt: $2 ($3)" && echo "Gemerkt: $2"
    exit ;;
--neu)
    rm -f "$CHAT_FILE"; log "gemerkter Chat vergessen"
    echo "Ab dem nächsten Start (systemctl --user restart xgelo-remote) beginnt ein neuer Chat."
    exit ;;
--loop)
    cd "$PROJECT" || exit 1
    fails=0; new_only=0
    while true; do
        until online; do log "kein Netz – neuer Versuch in 10 s"; sleep 10; done
        load_chat
        if (( new_only )); then CHAT_ID=""; CHAT_UUID=""; fi
        began=$SECONDS; helper=""
        if [[ -n "$CHAT_ID" ]]; then
            step=1; log "start: gemerkter Chat $CHAT_ID"
            claude remote-control --session-id "$CHAT_ID"
        elif [[ -n "$CHAT_UUID" ]]; then
            step=2; log "start: Verlauf $CHAT_UUID von der Platte"
            confirm_resume & helper=$!
            claude --remote-control=xg-elo --permission-mode auto --resume "$CHAT_UUID"
        else
            step=3; log "start: claude remote-control in $PROJECT"
            claude remote-control
        fi
        code=$?
        [[ -n "$helper" ]] && kill "$helper" 2>/dev/null
        log "beendet (Stufe $step, Code $code) – Neustart in 30 s"
        if (( SECONDS - began >= FAST )); then
            fails=0
        elif online; then
            fails=$((fails + 1))
        fi
        if (( fails >= TRIES )); then
            fails=0
            if (( step == 1 )); then
                log "Chat $CHAT_ID nicht mehr erreichbar, weiter mit dem Verlauf von der Platte"
                save_chat "" "$CHAT_UUID"
            elif (( step == 2 )); then
                log "Verlauf $CHAT_UUID lässt sich nicht öffnen, weiter mit einem neuen Chat"
                new_only=1       # die Datei bleibt: der nächste Systemstart versucht es wieder
            fi
        fi
        sleep 30
    done ;;
esac

if tmux -L "$SOCKET" has-session -t "$SESSION" 2>/dev/null; then
    log "Sitzung $SESSION läuft bereits"
    exit 0
fi
log "starte tmux-Sitzung $SESSION (Socket $SOCKET)"
exec tmux -L "$SOCKET" new-session -d -s "$SESSION" -c "$PROJECT" "$SCRIPT" --loop
