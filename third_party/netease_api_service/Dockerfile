FROM ac2-registry.cn-hangzhou.cr.aliyuncs.com/ac2/base:alinux3.2104-py312

ENV NODE_ENV=production
ENV NODE_VERSION=20.18.1
ENV PATH=/opt/node/bin:$PATH

WORKDIR /app

RUN curl -fsSL "https://npmmirror.com/mirrors/node/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.gz" -o /tmp/node.tar.gz \
    && mkdir -p /opt/node \
    && tar -xzf /tmp/node.tar.gz -C /opt/node --strip-components=1 \
    && rm -f /tmp/node.tar.gz \
    && node --version \
    && npm --version

COPY package.json package-lock.json ./
RUN npm ci --omit=dev

EXPOSE 3000

CMD ["npm", "start"]
