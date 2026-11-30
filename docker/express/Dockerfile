FROM node:22-bookworm-slim
LABEL io.patchwork.runtime="node"
LABEL io.patchwork.workspace-layout="2"

ENV NODE_ENV=development
ENV NPM_CONFIG_UPDATE_NOTIFIER=false

RUN useradd --create-home --shell /bin/bash runner

WORKDIR /opt/patchwork/node

COPY package.json package-lock.json ./

RUN npm ci --omit=optional && \
    npm cache clean --force

WORKDIR /workspace

USER runner

CMD ["tail", "-f", "/dev/null"]
