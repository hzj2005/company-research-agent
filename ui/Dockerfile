# 前端镜像：构建 React 产物 + nginx 托管，并把 /api 反代到后端。
# 构建时传 VITE_API_URL="" → 前端所有请求走同源相对路径 /api/...，
# 由 nginx 转发到 backend:8000，浏览器只暴露一个端口，不需要配 CORS。
FROM node:20-alpine AS build
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui/ ./
# 空串要用 --build-arg VITE_API_URL= 显式传入；未被 import.meta.env 定义时用 ?? 回落到 localhost
ARG VITE_API_URL=""
ENV VITE_API_URL=$VITE_API_URL
RUN npm run build

FROM nginx:1.27-alpine
COPY --from=build /ui/dist/ /usr/share/nginx/html/
COPY ui/nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1
