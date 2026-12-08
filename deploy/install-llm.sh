#!/usr/bin/env bash
# Richtet ein Sprachmodell auf diesem Rechner ein (Ollama) und stellt Fünfliber darauf ein: Gegenparteien ohne
# Regel ordnet dann ein Modell ein, das hier läuft – nichts davon verlässt den Rechner.
# Als root im Projektordner ausführen, nach deploy/install.sh:
#   ./deploy/install-llm.sh
#
# Braucht rund 8 GB Arbeitsspeicher und 10 GB Platte; eine Grafikkarte ist nicht nötig. Geladen werden Ollama
# (1,7 GB, mit Prüfsumme) und das Modell (3,3 GB). Ein Stapel von 40 Gegenparteien dauert ohne Grafikkarte ein
# bis zwei Minuten und läuft im Hintergrund.
#
#   LLM_MODEL=gemma3:4b ./deploy/install-llm.sh     ein anderes Modell aus dem Verzeichnis von Ollama
#   LLM_THREADS=4 ./deploy/install-llm.sh           Zahl der Rechen-Threads (Vorgabe: die Prozessoren, höchstens 6)
#   LLM_ENABLE=0 ./deploy/install-llm.sh            alles einrichten, das Sprachmodell in Fünfliber aber aus lassen:
#                                                   Adresse und Modell sind eingetragen, eingeschaltet wird es
#                                                   später unter Einstellungen → Sprachmodell → Anbieter
#
# Ein zweiter Lauf bringt Ollama auf die hier festgeschriebene Fassung und richtet Modell und Einstellungen neu ein.
# Wieder entfernen: systemctl disable --now ollama; rm -rf /usr/bin/ollama /usr/lib/ollama /usr/share/ollama
#                   /etc/systemd/system/ollama.service; userdel ollama – und in Fünfliber das Sprachmodell ausschalten.
set -euo pipefail

# Fassung und Prüfsummen sind festgeschrieben: Geladen wird genau das, was geprüft wurde.
OLLAMA_VERSION=v0.40.21
declare -A OLLAMA_SHA256=(
  [amd64]=cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b
  [arm64]=3c1ea88ea926ff2996ded5d2062a4fca3cccde198b2b3997603b10d121a8be67
)
MODEL="${LLM_MODEL:-qwen3.5:4b}"
NAME=fuenfliber                    # unter diesem Namen spricht Fünfliber das Modell an
API=http://127.0.0.1:11434
APP_DIR=/opt/fuenfliber
ENV_FILE=/etc/fuenfliber.env

if [[ $EUID -ne 0 ]]; then echo "Bitte als root ausführen (z. B. mit sudo)." >&2; exit 1; fi
if [[ ! -x "$APP_DIR/venv/bin/python" ]]; then echo "Zuerst Fünfliber installieren: ./deploy/install.sh" >&2; exit 1; fi
case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64 | arm64) ARCH=arm64 ;;
  *) echo "Für diesen Prozessor ($(uname -m)) gibt es kein Paket von Ollama." >&2; exit 1 ;;
esac

RAM_MB=$(awk '/MemTotal/ {print int($2 / 1024)}' /proc/meminfo)
if ((RAM_MB < 7000)); then
  echo "Hinweis: Dieser Rechner hat nur ${RAM_MB} MB Arbeitsspeicher. Das Modell belegt geladen rund 4 GB;"
  echo "         mit weniger als 8 GB wird es eng und langsam."
fi

# Mehr Threads als Prozessoren bremsen das Modell bis zum Stillstand – und in einem Container sieht Ollama die
# Prozessoren des ganzen Rechners. Darum steht die Zahl fest im Modell. Mehr als 6 bringen kaum etwas: Die
# Geschwindigkeit hängt dann am Arbeitsspeicher.
CPUS=$(nproc)
THREADS="${LLM_THREADS:-$((CPUS < 6 ? CPUS : 6))}"
if ! [[ "$THREADS" =~ ^[1-9][0-9]*$ ]]; then echo "LLM_THREADS muss eine Zahl sein." >&2; exit 1; fi

echo "==> Ollama $OLLAMA_VERSION"
if [[ "$(ollama -v 2>/dev/null | tail -1 | awk '{print $NF}')" == "${OLLAMA_VERSION#v}" ]]; then
  echo "    ist schon installiert."
else
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq zstd curl ca-certificates >/dev/null
  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT
  curl -fL --retry 3 --progress-bar -o "$TMP/ollama.tar.zst" \
    "https://github.com/ollama/ollama/releases/download/$OLLAMA_VERSION/ollama-linux-$ARCH.tar.zst"
  if ! echo "${OLLAMA_SHA256[$ARCH]}  $TMP/ollama.tar.zst" | sha256sum -c - >/dev/null; then
    echo "Die Prüfsumme des geladenen Pakets stimmt nicht. Es wird nichts installiert." >&2; exit 1
  fi
  systemctl stop ollama 2>/dev/null || true
  rm -rf /usr/lib/ollama
  tar --use-compress-program=unzstd -x -C /usr -f "$TMP/ollama.tar.zst"
fi

echo "==> Dienst (nur von diesem Rechner aus erreichbar)"
id ollama &>/dev/null || useradd -r -s /bin/false -U -m -d /usr/share/ollama ollama
cat > /etc/systemd/system/ollama.service <<'DIENST'
[Unit]
Description=Ollama: Sprachmodell fuer Fuenfliber
After=network-online.target

[Service]
ExecStart=/usr/bin/ollama serve
User=ollama
Group=ollama
Restart=always
RestartSec=3
# nur lokal; ein Modell zur Zeit; fuenf Minuten nach der letzten Anfrage gibt es den Arbeitsspeicher frei
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_KEEP_ALIVE=5m"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_MAX_LOADED_MODELS=1"
# Auftrag, Kategorien und 40 Gegenparteien brauchen mehr als die Vorgabe von 4096
Environment="OLLAMA_CONTEXT_LENGTH=8192"

[Install]
WantedBy=multi-user.target
DIENST
systemctl daemon-reload
systemctl enable ollama >/dev/null 2>&1 || true
systemctl restart ollama
for _ in $(seq 1 30); do curl -fs "$API/api/version" >/dev/null 2>&1 && break; sleep 1; done
if ! curl -fs "$API/api/version" >/dev/null; then
  echo "Ollama antwortet nicht: journalctl -u ollama -n 30" >&2; exit 1
fi

echo "==> Modell $MODEL ($THREADS Threads)"
ollama pull "$MODEL"
MODELFILE=$(mktemp)
printf 'FROM %s\nPARAMETER num_thread %s\n' "$MODEL" "$THREADS" > "$MODELFILE"
chmod 644 "$MODELFILE"
ollama create "$NAME" -f "$MODELFILE" >/dev/null
rm -f "$MODELFILE"

echo "==> Probe: eine Frage ans Modell"
START=$(date +%s)
ANSWER=$(curl -fs -m 600 "$API/v1/chat/completions" -H 'Content-Type: application/json' -d "{
  \"model\": \"$NAME\", \"temperature\": 0, \"stream\": false, \"reasoning_effort\": \"none\",
  \"messages\": [{\"role\": \"user\", \"content\": \"Antworte mit einem Wort: Was kauft man in einer Baeckerei?\"}]}" \
  | python3 -c 'import json, sys; print((json.load(sys.stdin)["choices"][0]["message"]["content"] or "").strip()[:60])') || true
if [[ -z "$ANSWER" ]]; then echo "Das Modell hat nicht geantwortet: journalctl -u ollama -n 30" >&2; exit 1; fi
echo "    Antwort nach $(($(date +%s) - START)) s: $ANSWER"

PROVIDER=local
if [[ "${LLM_ENABLE:-1}" == "0" ]]; then PROVIDER=off; fi
echo "==> Fünfliber auf das Modell einstellen"
# Antworten erst als Vorschlag: Ein kleines Modell liegt öfter daneben, und eine falsche Regel wiederholt sich.
(
  set -a
  # shellcheck disable=SC1090
  [[ -f "$ENV_FILE" ]] && . "$ENV_FILE"
  set +a
  cd "$APP_DIR"
  runuser -u fuenfliber -- venv/bin/python -c "
from app import llm
llm.update({'provider': '$PROVIDER', 'base_url': '$API/v1', 'model': '$NAME', 'auto': '1', 'review': '1', 'no_think': '1'})
"
)

echo
if [[ "$PROVIDER" == "off" ]]; then
  echo "Fertig. Das Modell «$MODEL» ist eingerichtet, in Fünfliber aber noch ausgeschaltet."
  echo "Einschalten: Einstellungen → Sprachmodell → Anbieter «Eigener Dienst» wählen und speichern;"
  echo "Adresse und Modell sind schon eingetragen."
else
  echo "Fertig. Fünfliber fragt jetzt das Modell «$MODEL» auf diesem Rechner."
  echo "Einstellungen dazu: Einstellungen → Sprachmodell."
fi
echo "Die Antworten warten unter Haushaltsbuch → Einordnung als Vorschläge auf eine Bestätigung."
