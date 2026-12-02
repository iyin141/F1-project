#!/bin/sh
# Build the frontend tree in ~/ui-e2e and serve it on :3999 against the live API. Log: /tmp/uib.log (ends with DONE).
cd ~/ui-e2e || exit 1
K=$(grep -h "^INTERNAL_API_KEY=" ~/F1-project-v2/.env | head -1 | cut -d= -f2-)
docker rm -f uiprev >/dev/null 2>&1
docker run --rm -v "$PWD":/w alpine chown -R "$(id -u):$(id -g)" /w >/dev/null 2>&1
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/w -w /w mcr.microsoft.com/playwright:v1.56.1-jammy sh -c "rm -rf .next && npm run build" > /tmp/uib.log 2>&1 \
  && docker run -d --name uiprev -u "$(id -u):$(id -g)" -e HOME=/tmp -p 3999:3000 -e BACKEND_URL=https://api.f1controlroomdocs.com -e BACKEND_API_URL=https://api.f1controlroomdocs.com \
     -e INTERNAL_API_KEY="$K" -e BACKEND_INTERNAL_API_KEY="$K" -v "$PWD":/w -w /w mcr.microsoft.com/playwright:v1.56.1-jammy npx next start >> /tmp/uib.log 2>&1
echo DONE >> /tmp/uib.log
