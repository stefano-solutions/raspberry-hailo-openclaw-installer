#!/usr/bin/env bash
#===============================================================================
# xG-Elo Bundesliga – Installation als systemd-Dienst (Raspberry Pi OS, Debian, Ubuntu)
#
#   ./deploy/install.sh              Dienste einrichten, erste Daten holen, starten
#   ./deploy/install.sh --no-import  ohne ersten Datenimport (macht später der Timer)
#   ./deploy/install.sh --check      vorher die Testsuite laufen lassen
#   ./deploy/install.sh --print      nur die erzeugten Unit-Dateien anzeigen
#   ./deploy/install.sh --uninstall  Dienste entfernen (Datenbank bleibt erhalten)
#
# Einstellungen per Umgebung: XGELO_USER, XGELO_DATA_DIR, XGELO_DB, XGELO_HOST,
# XGELO_PORT, PYTHON. Keine Pakete, kein venv: nur python3 (>= 3.10).
#===============================================================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_DIR="$APP_DIR/deploy"
UNIT_DIR=/etc/systemd/system

DO_IMPORT=true
DO_CHECK=false
PRINT_ONLY=false
UNINSTALL=false
for arg in "$@"; do
    case "$arg" in
        --no-import) DO_IMPORT=false ;;
        --check) DO_CHECK=true ;;
        --print) PRINT_ONLY=true ;;
        --uninstall) UNINSTALL=true ;;
        -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unbekannte Option: $arg" >&2; exit 2 ;;
    esac
done

if [[ $EUID -ne 0 && $PRINT_ONLY == false ]]; then
    exec sudo --preserve-env=XGELO_USER,XGELO_DATA_DIR,XGELO_DB,XGELO_HOST,XGELO_PORT,PYTHON "$0" "$@"
fi

RUN_USER="${XGELO_USER:-${SUDO_USER:-$(id -un)}}"
RUN_GROUP="$(id -gn "$RUN_USER")"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
DATA_DIR="${XGELO_DATA_DIR:-$RUN_HOME/.local/share/xgelo}"
DB="${XGELO_DB:-$DATA_DIR/xgelo.sqlite}"
HOST="${XGELO_HOST:-0.0.0.0}"
PORT="${XGELO_PORT:-8780}"
PYTHON="${PYTHON:-$(command -v python3 || true)}"

say() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mWARNUNG:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31mFEHLER:\033[0m %s\n' "$*" >&2; exit 1; }

render() {
    sed -e "s|@USER@|$RUN_USER|g" -e "s|@GROUP@|$RUN_GROUP|g" -e "s|@APP_DIR@|$APP_DIR|g" \
        -e "s|@DATA_DIR@|$DATA_DIR|g" -e "s|@DB@|$DB|g" -e "s|@HOST@|$HOST|g" \
        -e "s|@PORT@|$PORT|g" -e "s|@PYTHON@|$PYTHON|g" "$1"
}

as_user() {
    (cd "$APP_DIR" && sudo -u "$RUN_USER" env XGELO_DATA_DIR="$DATA_DIR" XGELO_DB="$DB" "$PYTHON" "$@")
}

if $UNINSTALL; then
    say "Dienste stoppen und entfernen"
    systemctl disable --now xgelo.service xgelo-update.timer xgelo-odds.timer 2>/dev/null || true
    rm -f "$UNIT_DIR/xgelo.service" "$UNIT_DIR/xgelo-update.service" "$UNIT_DIR/xgelo-update.timer" \
        "$UNIT_DIR/xgelo-odds.service" "$UNIT_DIR/xgelo-odds.timer"
    systemctl daemon-reload
    say "Entfernt. Datenbank bleibt in $DATA_DIR"
    exit 0
fi

[[ -n "$PYTHON" ]] || die "python3 nicht gefunden"
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python >= 3.10 nötig ($("$PYTHON" -V))"
[[ "$PORT" =~ ^[0-9]+$ ]] || die "XGELO_PORT ist keine Zahl: $PORT"

if $PRINT_ONLY; then
    for f in xgelo.service xgelo-update.service xgelo-update.timer xgelo-odds.service xgelo-odds.timer; do
        echo "### $UNIT_DIR/$f"
        render "$DEPLOY_DIR/$f"
        echo
    done
    exit 0
fi

if ! command -v systemctl >/dev/null || [[ ! -d /run/systemd/system ]]; then
    die "systemd läuft hier nicht (Container oder WSL ohne systemd?). Ohne Dienste geht es mit
       cd $APP_DIR && python3 -m xgelo run      (Webseite und Aktualisierung in einem Prozess)"
fi
sudo -u "$RUN_USER" test -r "$APP_DIR/xgelo/__main__.py" \
    || die "$RUN_USER kann $APP_DIR nicht lesen – Projekt in ein Verzeichnis dieses Benutzers legen"

if $DO_CHECK; then
    say "Testsuite"
    (cd "$APP_DIR" && sudo -u "$RUN_USER" "$PYTHON" -m unittest discover -s tests -t . -q) || die "Tests fehlgeschlagen"
fi

say "Datenverzeichnis $DATA_DIR (Benutzer $RUN_USER)"
install -d -o "$RUN_USER" -g "$RUN_GROUP" -m 0755 "$DATA_DIR"
[[ "$(dirname "$DB")" == "$DATA_DIR" ]] || install -d -o "$RUN_USER" -g "$RUN_GROUP" -m 0755 "$(dirname "$DB")"
if [[ ! -e "$DATA_DIR/xgelo.env" ]]; then
    install -o "$RUN_USER" -g "$RUN_GROUP" -m 0644 "$DEPLOY_DIR/xgelo.env.example" "$DATA_DIR/xgelo.env"
fi
as_user -m xgelo --db "$DB" init

if $DO_IMPORT; then
    say "Erster Datenimport von Understat (alle Saisons, dauert einige Minuten)"
    if ! as_user -m xgelo --db "$DB" update; then
        warn "Import unvollständig oder fehlgeschlagen – der Timer versucht es erneut."
        warn "Manuell: cd $APP_DIR && python3 -m xgelo --db $DB update"
    fi
fi

say "systemd-Units installieren"
for f in xgelo.service xgelo-update.service xgelo-update.timer xgelo-odds.service xgelo-odds.timer; do
    render "$DEPLOY_DIR/$f" > "$UNIT_DIR/$f"
    chmod 0644 "$UNIT_DIR/$f"
done
systemctl daemon-reload
systemctl enable --now xgelo.service xgelo-update.timer xgelo-odds.timer
systemctl restart xgelo.service

sleep 1
if systemctl is-active --quiet xgelo.service; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
    say "Fertig: http://${ip:-localhost}:$PORT/"
    say "Status: systemctl status xgelo · Aktualisierung: systemctl list-timers xgelo-update.timer"
else
    die "xgelo.service läuft nicht – journalctl -u xgelo -n 50"
fi
