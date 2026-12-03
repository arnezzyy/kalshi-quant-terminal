#!/usr/bin/env bash
# Securely install a Kalshi API private key + key ID for this project.
#
#   ./scripts/install_kalshi_key.sh prod ~/Downloads/<your-kalshi-key-file>
#
# - copies the key to keys/kalshi-<env>.pem with permissions 600 (folder 700)
# - verifies it parses as an RSA/Ed25519 private key and that git ignores it
# - asks for the Key ID without echoing it and writes it into .env (600)
# - never prints key material or the key ID
set -euo pipefail
ENVNAME="${1:-}"; SRC="${2:-}"
if [[ "$ENVNAME" != "prod" && "$ENVNAME" != "demo" ]] || [[ -z "$SRC" ]]; then
  echo "usage: $0 prod|demo /path/to/private-key-file"; exit 2
fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/keys/kalshi-$ENVNAME.pem"
UPPER=$(echo "$ENVNAME" | tr a-z A-Z)

[[ -f "$SRC" ]] || { echo "key file not found: $SRC"; exit 1; }
mkdir -p "$ROOT/keys"; chmod 700 "$ROOT/keys"
umask 077
cp "$SRC" "$DEST"; chmod 600 "$DEST"

"$ROOT/backend/.venv/bin/python" - "$DEST" <<'PY'
import sys
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
k = serialization.load_pem_private_key(open(sys.argv[1], "rb").read(), password=None)
kind = "RSA-%d" % k.key_size if isinstance(k, rsa.RSAPrivateKey) else ("Ed25519" if isinstance(k, ed25519.Ed25519PrivateKey) else None)
if not kind:
    sys.exit("unsupported key type")
print(f"key parses OK ({kind})")
PY

cd "$ROOT"
git check-ignore -q "keys/kalshi-$ENVNAME.pem" && echo "git: keys/kalshi-$ENVNAME.pem is IGNORED (will never be committed)" \
  || { echo "ERROR: key is not gitignored"; exit 1; }

[[ -f .env ]] || cp .env.example .env
chmod 600 .env
read -r -s -p "Paste your Kalshi $UPPER Key ID (input hidden), then press Enter: " KID; echo
[[ "$KID" =~ ^[0-9a-fA-F-]{20,64}$ ]] || { echo "That doesn't look like a Kalshi key ID (UUID). Nothing written."; exit 1; }
KQT_KID="$KID" KQT_VAR="KALSHI_${UPPER}_KEY_ID" KQT_PATHVAR="KALSHI_${UPPER}_PRIVATE_KEY_PATH" \
KQT_PATH="keys/kalshi-$ENVNAME.pem" "$ROOT/backend/.venv/bin/python" - <<'PY'
import os, re
p = ".env"; s = open(p).read()
for var, val in ((os.environ["KQT_VAR"], os.environ["KQT_KID"]), (os.environ["KQT_PATHVAR"], os.environ["KQT_PATH"])):
    line = f"{var}={val}"
    s = re.sub(rf"^{var}=.*$", line, s, flags=re.M) if re.search(rf"^{var}=", s, flags=re.M) else s + f"\n{line}\n"
open(p, "w").write(s)
PY
unset KID
echo ".env updated (permissions: $(stat -f %Sp .env)). key file permissions: $(stat -f %Sp "$DEST")"
echo "Done. Delete the original download if you no longer need it: $SRC"
