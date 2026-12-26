# The analyst console. Build from the repo root: docker compose --profile ui build
FROM node:26.15.1-alpine3.25 AS build
RUN npm install --global pnpm@12.30.1
WORKDIR /app
COPY console/package.json console/pnpm-lock.yaml console/pnpm-workspace.yam[l] console/.npmrc ./
RUN pnpm install --frozen-lockfile
COPY console/ ./
# The /api rewrite is fixed at build time.
ENV GATEWAY_URL=http://gateway:8000 NEXT_TELEMETRY_DISABLED=1
RUN pnpm build

FROM node:26.15.1-alpine3.25
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3100
WORKDIR /app
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
USER node
EXPOSE 3100
CMD ["node", "server.js"]
