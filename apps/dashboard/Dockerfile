# syntax=docker/dockerfile:1.7
# =============================================================================
# Dashboard Dockerfile — Next.js 15 Standalone Multi-Stage (Node 22 Alpine)
# Build context: repository root (honors root .dockerignore)
# =============================================================================

FROM node:22-alpine AS deps

RUN apk add --no-cache libc6-compat

WORKDIR /app

COPY apps/dashboard/package.json apps/dashboard/package-lock.json ./
RUN npm ci --no-audit --no-fund

# =============================================================================
# Build stage (Next.js output: "standalone" from apps/dashboard/next.config.ts)
# =============================================================================
FROM node:22-alpine AS builder

WORKDIR /app

COPY --from=deps /app/node_modules ./node_modules
COPY apps/dashboard/ ./

# Ensure public/ exists even when no static public assets are committed
RUN mkdir -p /app/public

ARG NEXT_PUBLIC_API_BASE_URL=/api/v1
ARG NEXT_PUBLIC_APP_NAME="Signal Desk — IT Freelance Job Hunter"
ARG NEXT_PUBLIC_DEFAULT_TIMEZONE=Asia/Ho_Chi_Minh

ENV NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_API_BASE_URL} \
    NEXT_PUBLIC_APP_NAME=${NEXT_PUBLIC_APP_NAME} \
    NEXT_PUBLIC_DEFAULT_TIMEZONE=${NEXT_PUBLIC_DEFAULT_TIMEZONE} \
    NEXT_TELEMETRY_DISABLED=1

RUN npm run build

# =============================================================================
# Production runner (non-root user `nextjs`)
# =============================================================================
FROM node:22-alpine AS runner

WORKDIR /app

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

RUN addgroup --system --gid 10001 nodejs \
    && adduser --system --uid 10001 --ingroup nodejs nextjs

COPY --from=builder --chown=nextjs:nodejs /app/public ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

USER nextjs

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/').then(r => process.exit(r.status < 500 ? 0 : 1)).catch(() => process.exit(1))"]

CMD ["node", "server.js"]
