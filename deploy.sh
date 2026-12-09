#!/usr/bin/env bash
# Deploy the kinesys service to the EC2 box. Run from the VM.
#   ./deploy.sh
# Config: KINESYS_BOX, KINESYS_SG_ID, KINESYS_SSH_KEY, KINESYS_AWSCLI
# (and KINESYS_SERVICE_BASE for the smoke test) — env, else
# ~/.config/kinesys/deploy.env (or $KINESYS_CONFIG), else the
# defaults below. No vars needed for the live box.
# Steps: rsync code -> apt deps (ffmpeg, fonts) -> venv + pip deps ->
# 2GB swapfile (the t3.micro has 909Mi RAM and whisper small needs it)
# -> warm the whisper model download -> systemd install/restart ->
# open port 8001 in the security group -> smoke test /health.
# Does NOT touch the gigglebitch API (:8000), Caddy, DNS, or the
# kinesys Vercel site.
set -euo pipefail

# Deploy config, wake-trigger pattern: env > config file > default.
# The config file is ~/.config/kinesys/deploy.env (or $KINESYS_CONFIG),
# plain shell assignments, e.g. KINESYS_BOX=ubuntu@1.2.3.4
# Env vars set before calling this script win over the file; the file
# wins over the defaults below, which are the values that work today.
# KINESYS_SERVICE_BASE is also read here, for the smoke test at the
# end — it must agree with the service's own SERVICE_BASE.
_CONFIG_FILE="${KINESYS_CONFIG:-$HOME/.config/kinesys/deploy.env}"
_env_box=${KINESYS_BOX:-} _env_sg=${KINESYS_SG_ID:-}
_env_key=${KINESYS_SSH_KEY:-} _env_awscli=${KINESYS_AWSCLI:-}
_env_service_base=${KINESYS_SERVICE_BASE:-}
if [ -f "$_CONFIG_FILE" ]; then
  # shellcheck disable=SC1090
  . "$_CONFIG_FILE"
fi
BOX=${_env_box:-${KINESYS_BOX:-ubuntu@54.204.96.124}}
SG=${_env_sg:-${KINESYS_SG_ID:-sg-06f9d6775c316b7a8}}
KEY=${_env_key:-${KINESYS_SSH_KEY:-/home/hatch/.ssh/bouncer-aws.pem}}
AWSCLI=${_env_awscli:-${KINESYS_AWSCLI:-/home/hatch/workspace/venvs/awscli/bin/aws}}
SERVICE_BASE=${_env_service_base:-${KINESYS_SERVICE_BASE:-https://api.casuconsulto.click:8001}}
REMOTE=/home/ubuntu/kinesys
unset _CONFIG_FILE _env_box _env_sg _env_key _env_awscli _env_service_base
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "== rsync code =="
rsync -az --delete \
  --exclude data/ --exclude __pycache__/ --exclude .git/ \
  -e "ssh -i $KEY -o StrictHostKeyChecking=accept-new" \
  "$HERE"/pipeline "$HERE"/server.py "$HERE"/worker.py \
  "$HERE"/static "$HERE"/kinesys.service \
  "$BOX:$REMOTE"/

echo "== remote setup =="
ssh -i "$KEY" "$BOX" bash -s <<'REMOTE_EOF'
set -euo pipefail
cd /home/ubuntu/kinesys
echo "-- apt deps --"
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ffmpeg fonts-noto-core
echo "-- venv + pip deps --"
if [ ! -x venv/bin/python ]; then python3 -m venv venv; fi
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q fastapi "uvicorn[standard]" python-multipart \
  faster-whisper numpy pillow httpx
echo "-- swap (2G) --"
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile >/dev/null
  sudo swapon /swapfile
  grep -q /swapfile /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
free -h | grep -i swap
echo "-- whisper model warm-up (downloads ~470MB from huggingface) --"
venv/bin/python -c "from faster_whisper import WhisperModel; m = WhisperModel('small', device='cpu', compute_type='int8'); print('model ok')"
echo "-- systemd --"
sudo cp kinesys.service /etc/systemd/system/kinesys.service
sudo systemctl daemon-reload
sudo systemctl enable kinesys.service >/dev/null
sudo systemctl restart kinesys.service
sleep 3
sudo systemctl status kinesys.service --no-pager | head -6
REMOTE_EOF

echo "== security group: open 8001 =="
if $AWSCLI ec2 describe-security-groups --group-ids "$SG" \
    --query "SecurityGroups[0].IpPermissions[?FromPort==\`8001\`]" \
    --output text | grep -q 8001; then
  echo "8001 already open"
else
  $AWSCLI ec2 authorize-security-group-ingress --group-id "$SG" \
    --protocol tcp --port 8001 --cidr 0.0.0.0/0
  echo "8001 opened"
fi

echo "== smoke test =="
# :8001 is TLS-only now (Caddy on api.casuconsulto.click:8001 ->
# 127.0.0.1:8002); the old http://<ip>:8001/health is dead.
curl -s "$SERVICE_BASE/health"; echo
curl -s -o /dev/null -w "upload page: %{http_code}\n" "$SERVICE_BASE/"
echo "deploy done: $SERVICE_BASE/"
