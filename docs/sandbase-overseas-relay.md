# SandBase 海外中转 / 代理配置指南

> **核心原理**：SandBase API 仅由后端服务器发起请求，终端用户的浏览器从不直连 SandBase。  
> 因此，当后端部署在**中国大陆服务器**（用于保证磁力金牛直连与嗨创固定白名单 IP 稳定）时，只需让后端请求 SandBase 的流量单独走海外中转域名或专用代理，其余所有业务流量保持国内直连即可。

---

## 方案一：海外轻量服务器 Nginx 反向代理（最稳定，推荐）

准备一台中国香港 / 新加坡 / 海外节点轻量服务器（带公网域名并配好 HTTPS 证书），在 Nginx 中新增如下 `server` 配置：

```nginx
server {
    listen 443 ssl http2;
    server_name sb-relay.your-domain.com;

    ssl_certificate     /etc/nginx/ssl/sb-relay.crt;
    ssl_certificate_key /etc/nginx/ssl/sb-relay.key;

    # 仅放行 SandBase API 路径
    location /v1/ {
        proxy_pass https://api.sandbase.ai/v1/;
        proxy_ssl_server_name on;
        proxy_ssl_name api.sandbase.ai;

        proxy_set_header Host api.sandbase.ai;
        proxy_set_header Authorization $http_authorization;
        proxy_set_header Content-Type $http_content_type;

        # 不透传大陆客户端真实 IP，由海外节点出口访问 SandBase
        proxy_set_header X-Forwarded-For "";
        proxy_set_header X-Real-IP "";

        proxy_connect_timeout 10s;
        proxy_read_timeout 30s;
    }

    location / {
        return 404;
    }
}
```

配置完成后，在本系统的 **「系统与配置 → SandBase API Key 多轮凭据池 → 海外中转 / 代理出口配置」** 中填写：
- **SandBase API 基地址**：`https://sb-relay.your-domain.com`

---

## 方案二：Cloudflare Workers + 自定义域名（零服务器成本）

1. 在 Cloudflare 控制台创建一个新的 Worker，粘贴以下脚本：

```javascript
export default {
  async fetch(request) {
    const url = new URL(request.url);
    if (!url.pathname.startsWith("/v1/")) {
      return new Response("Not Found", { status: 404 });
    }

    const targetUrl = new URL(url.pathname + url.search, "https://api.sandbase.ai");
    const headers = new Headers();
    const auth = request.headers.get("Authorization");
    const contentType = request.headers.get("Content-Type");
    if (auth) headers.set("Authorization", auth);
    if (contentType) headers.set("Content-Type", contentType);

    return fetch(targetUrl.toString(), {
      method: request.method,
      headers,
      body: request.method === "GET" || request.method === "HEAD" ? undefined : request.body,
    });
  },
};
```

2. **重要**：不要直接使用默认的 `*.workers.dev`（国内节点常被阻断或不稳定），请在 Worker 的 **Triggers → Custom Domains** 中绑定一个你自己的域名（例如 `sb-relay.your-domain.com`）。
3. 在本系统 **「系统与配置 → SandBase API Key 多轮凭据池 → 海外中转 / 代理出口配置」** 中填写 `https://sb-relay.your-domain.com`，点击 **「测试连通性」** 验证返回 `SandBase 网络连通正常，未检测到地区拦截` 后保存。

---

## 方案三：环境变量兜底配置（`.env`）

除了在后台页面可视化配置外，也支持在后端 `.env` 中配置默认值（优先级：**后台页面配置 > `.env` 环境变量 > 默认直连**）：

```env
# 方式 A：自定义海外中转域名
SANDBASE_BASE_URL=https://sb-relay.your-domain.com

# 方式 B：SandBase 专用代理（仅作用于 SandBase 请求，支持 http / https / socks5）
SANDBASE_PROXY_URL=http://user:password@your-overseas-ip:3128
```

---

## 方案四：同机 Docker 运行 Clash / mihomo 复用现有订阅节点（零额外费用）

如果希望直接在大陆服务器上复用你现有的 Clash 订阅节点（VMess / VLESS / Trojan / Shadowsocks 等），可在服务器上随项目一起运行一个轻量 `mihomo`（Clash Meta）容器，**仅监听本机回环地址 `127.0.0.1:7890`、不开启系统全局代理**，让后端只有 SandBase 请求走该端口。

### 1. 上传 Clash 配置文件（切勿提交到 Git）

从你本机 Clash 客户端导出正在使用的配置文件，重命名为 **`agency.yaml`** 并上传到服务器的 `deploy/clash/agency.yaml`（也可以直接在后台 **「系统与配置 → SandBase 短链池 → 代理模式 → 导入 agency.yaml」** 一键上传保存；项目根目录 [.gitignore](../.gitignore) 已默认忽略 `deploy/clash/*.yaml` 防止订阅密钥泄露），确保文件顶部包含以下端口设置：

```yaml
mixed-port: 7890
allow-lan: false
mode: rule
```

### 2. 启动 Clash / mihomo 容器

在服务器上创建 `deploy/clash/docker-compose.yml`：

```yaml
services:
  mihomo:
    image: metacubex/mihomo:latest
    container_name: sandbase-clash
    restart: unless-stopped
    ports:
      # 仅绑定 127.0.0.1，避免代理端口暴露到公网
      - "127.0.0.1:7890:7890"
    volumes:
      - ./agency.yaml:/root/.config/mihomo/config.yaml:ro
```

启动容器：

```bash
cd deploy/clash
docker compose up -d
```

### 3. 在系统后台填入代理地址并测活

1. 进入本系统 **「系统与配置 → SandBase API Key 多轮凭据池 → 海外中转 / 代理出口配置」**；
2. **SandBase 专用代理 URL** 填入：`http://127.0.0.1:7890`（若你本机调试也开着 Clash，同样填本机 Clash 客户端「设置」里的混合端口，如 `http://127.0.0.1:7890` 或 `http://127.0.0.1:7897`）；
3. 点击 **「测试连通性」**，确认返回 `SandBase 网络连通正常，未检测到地区拦截` 后点击 **「保存出口配置」**。

> **安全与隔离说明**：容器只监听 `127.0.0.1:7890` 且未设置系统 `HTTP_PROXY` 环境变量，因此磁力金牛、快手创作者平台与嗨创（白名单 IP）仍全部走服务器原生国内网络直连。
