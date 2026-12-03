#!/usr/bin/env bash
# Start the Next.js dashboard on http://localhost:3000
set -euo pipefail
cd "$(dirname "$0")/../frontend"
[ -f .env.local ] || cp .env.local.example .env.local
[ -d node_modules ] || npm install
exec npm run dev -- -p 3100
