# Builds the app, then serves only the built files with Caddy: the final image holds dist/
# and the Caddyfile, with no node_modules and no source.
FROM node:24-alpine AS build

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# The commit the app is built from, and when: a new commit runs the build again, so both change
ARG APP_COMMIT=dev
RUN VITE_APP_COMMIT="$APP_COMMIT" VITE_APP_BUILT_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)" npm run build

FROM caddy:2-alpine

COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/dist /srv

# Run Caddy as an unprivileged user, not root. It may write only its own state, under
# /config and /data; the site files and the Caddyfile stay root-owned. Port 5173 is above
# 1024, so binding it needs no extra capability.
RUN addgroup -S -g 10001 app \
    && adduser -S -D -H -u 10001 -G app -h /data app \
    && chown -R app:app /config /data
USER app

EXPOSE 5173
