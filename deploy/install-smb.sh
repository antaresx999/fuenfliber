#!/usr/bin/env bash
# Richtet die Netzwerk-Freigabe «fuenfliber» ein (Samba): Was dort abgelegt wird, liest Fünfliber von selbst ein.
# Als root im Projektordner ausführen, nach deploy/install.sh:
#   ./deploy/install-smb.sh
# Das Skript fragt nach dem Passwort der Freigabe. Ohne Rückfrage: SMB_PASSWORD=… ./deploy/install-smb.sh
# Ein zweiter Lauf schreibt die Einstellungen der Freigabe neu und fragt, ob das Passwort ändern soll.
#
# Sichtbar ist danach nur die Freigabe «fuenfliber»: Was Samba von Haus aus mitbringt – das Heimverzeichnis des
# angemeldeten Benutzers ([homes]) und die Drucker ([printers], [print$]) – wird abgeschaltet. Wer diese
# Freigaben auf demselben Rechner selbst braucht: SMB_KEEP_DEFAULTS=1 ./deploy/install-smb.sh
set -euo pipefail

SHARE_USER="${SMB_USER:-fuenfliber-smb}"
ENV_FILE=/etc/fuenfliber.env
CONF=/etc/samba/fuenfliber.conf

if [[ $EUID -ne 0 ]]; then echo "Bitte als root ausführen (z. B. mit sudo)." >&2; exit 1; fi
if ! id fuenfliber &>/dev/null; then echo "Zuerst Fünfliber installieren: ./deploy/install.sh" >&2; exit 1; fi

INBOX=$( (. "$ENV_FILE" 2>/dev/null; echo "${FUENFLIBER_INBOX:-}") )
INBOX="${INBOX:-/var/lib/fuenfliber/eingang}"

echo "==> Samba installieren"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq samba >/dev/null

echo "==> Eingangsordner $INBOX"
mkdir -p "$INBOX"
chown fuenfliber:fuenfliber "$INBOX"
chmod 770 "$INBOX"

echo "==> Benutzer der Freigabe: $SHARE_USER"
# Ein eigenes Konto nur für die Anmeldung an der Freigabe – ohne Shell, ohne Heimverzeichnis.
id "$SHARE_USER" &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin "$SHARE_USER"
if [[ -n "${SMB_PASSWORD:-}" ]]; then
  printf '%s\n%s\n' "$SMB_PASSWORD" "$SMB_PASSWORD" | smbpasswd -a -s "$SHARE_USER" >/dev/null
elif pdbedit -L -u "$SHARE_USER" &>/dev/null; then
  # Das Konto hat schon ein Passwort: nur auf Wunsch ändern (ohne Terminal bleibt es, wie es ist)
  answer=n
  if [[ -t 0 ]]; then read -r -p "Passwort der Freigabe ändern? [j/N] " answer; fi
  if [[ "$answer" =~ ^[jJyY] ]]; then smbpasswd "$SHARE_USER"; else echo "    Das Passwort bleibt, wie es ist."; fi
else
  smbpasswd -a "$SHARE_USER"
fi
smbpasswd -e "$SHARE_USER" >/dev/null

echo "==> Freigabe einrichten"
# Angemeldet wird als $SHARE_USER; geschrieben wird als «fuenfliber», damit der Dienst die Dateien lesen und
# nach dem Einlesen entfernen kann.
{
  if [[ -z "${SMB_KEEP_DEFAULTS:-}" ]]; then
    # Ein Abschnitt, der ein zweites Mal vorkommt, ergänzt den ersten: So lassen sich die Freigaben abschalten,
    # die in der mitgelieferten smb.conf stehen, ohne diese Datei umzuschreiben.
    cat <<'VORGABEN'
[global]
   load printers = no
   printcap name = /dev/null
   disable spoolss = yes

[homes]
   available = no
   browseable = no

[printers]
   available = no
   browseable = no

[print$]
   available = no
   browseable = no

VORGABEN
  fi
  cat <<FREIGABE
[fuenfliber]
   comment = Eingang von Fuenfliber: Bankdateien hier ablegen
   path = $INBOX
   valid users = $SHARE_USER
   force user = fuenfliber
   force group = fuenfliber
   read only = no
   browseable = yes
   guest ok = no
   create mask = 0660
   directory mask = 0770
FREIGABE
} > "$CONF"
grep -qxF "include = $CONF" /etc/samba/smb.conf || printf '\ninclude = %s\n' "$CONF" >> /etc/samba/smb.conf
testparm -s >/dev/null 2>&1 || { echo "Die Samba-Einstellungen sind fehlerhaft: testparm -s" >&2; exit 1; }

systemctl enable smbd >/dev/null 2>&1 || true
systemctl restart smbd

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo "Fertig. Freigabe:  smb://${IP:-rechner}/fuenfliber   (Windows: \\\\${IP:-rechner}\\fuenfliber)"
echo "Anmelden als:      $SHARE_USER"
echo "Was dort abgelegt wird, liest Fünfliber innert einer Minute ein und entfernt es aus der Freigabe."
echo "Dateien, die sich nicht lesen lassen, liegen danach im Unterordner «fehler», mit dem Grund daneben."
