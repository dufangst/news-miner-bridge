# News Miner on EKS

目标集群：`arn:aws:eks:us-east-1:836283271654:cluster/gx-adx-eks-ue1`  
目标命名空间：`test`

> 实际集群 ARN 以 `config.env` 和你的 `kubectl` context 为准。`deploy.sh` 会检查当前 context，不一致时拒绝部署。

## 1. 部署前准备

### 1.1 构建并推送 Bridge 镜像

推荐使用仓库内置的 GitHub Actions。推送到 `main` 分支后，workflow 会先运行测试，再在 `linux/amd64` runner 上构建并推送 Docker Hub：

```text
docker.io/<DOCKERHUB_USERNAME>/news-miner-bridge:<tag>
```

在 GitHub 仓库的 `Settings → Secrets and variables → Actions` 中添加：

- `DOCKERHUB_USERNAME`：Docker Hub 用户名，例如 `dufangst`
- `DOCKERHUB_TOKEN`：Docker Hub 的 Access Token，不要使用登录密码

workflow 会生成以下标签：

- `sha-<短提交号>`：每次构建都可追溯
- `main`：默认分支
- `latest` 和 `0.1.0`：仅默认分支
- `v1.2.3`：推送语义化版本 tag 时生成 `1.2.3`

部署时把 `config.env` 中的 `IMAGE_TAG` 设置为实际要部署的标签，例如：

```env
IMAGE_PREFIX=docker.io/dufangst/news-miner-bridge
IMAGE_TAG=0.1.0
```

也可以在本机构建；需要安装 Docker：

```bash
cd deploy/k8s
cp config.env.example config.env
# 填写 DEEPSEEK_API_KEY、镜像前缀、飞书/企业微信参数
DOCKER_DEFAULT_PLATFORM=linux/amd64 ./build-push.sh
```

如果使用私有镜像仓库，先创建 pull secret，并把名字填到 `IMAGE_PULL_SECRET`：

```bash
kubectl -n test create secret docker-registry news-miner-pull \
  --docker-server=<registry> \
  --docker-username=<user> \
  --docker-password=<password>
```

### 1.2 生成清单并部署

```bash
./deploy.sh
```

`render.py` 会生成 `generated/`，其中 `auto-secrets.env` 会复用已生成的内部密钥，重复部署不会改变。不要删除该文件，否则 Crawl4AI/Bridge 的共享 token 会变化。Bridge 与 GPT-Researcher 分别使用 PVC 下的 `bridge-data`、`gptr-outputs` 子目录，并由 initContainer 处理写权限。

### 1.3 检查服务

```bash
kubectl -n test get pods,svc,ingress
kubectl -n test port-forward svc/bridge 8088:8088
curl -s http://127.0.0.1:8088/healthz | python3 -m json.tool
```

`healthz` 中的 `configured_channels` 是群推送渠道，`chat_channels` 是自建应用聊天渠道；两者互不影响。

### 1.4 共用现有 ALB 的子路径

如果不希望申请新域名，可以把 Bridge 挂到现有 ALB 的路径下，例如 `https://nt-us.touchwowads.com/tsnews`。

```env
INGRESS_ENABLED=true
INGRESS_CLASS=alb
INGRESS_HOST=nt-us.touchwowads.com
INGRESS_PATH=/tsnews
INGRESS_ALB_GROUP=ntf-twad
INGRESS_ALB_CERT_ARN=arn:aws:acm:us-east-1:836283271654:certificate/xxx
INGRESS_ALB_GROUP_ORDER=-1
PUBLIC_BASE_PATH=/tsnews
```

说明：

- `INGRESS_ALB_GROUP` 必须与现有 Ingress 一致，才会复用同一个 ALB。
- 同一个 group 内的 Ingress 必须使用相同的 `target-type`；现有成员是 `instance`，Bridge 的 Service 因此是 `NodePort`。
- `INGRESS_ALB_GROUP_ORDER` 必须小于现有 `/*` 规则的顺序，否则会被兜底路由吞掉，表现为 204 或落到别的服务。
- ALB 不会剥离路径前缀，所以 `PUBLIC_BASE_PATH` 必须与 `INGRESS_PATH` 一致，Bridge 会在内部剥离。
- 如果 ACM 证书只覆盖 `nt-us.touchwowads.com`，不要新增 `tsnews` 子域名；子域名会 TLS 握手失败。

飞书回调地址填写：

```text
https://nt-us.touchwowads.com/tsnews/webhooks/feishu
```

企业微信回调地址填写：

```text
https://nt-us.touchwowads.com/tsnews/webhooks/wecom
```

验证：

```bash
curl -s https://nt-us.touchwowads.com/tsnews/healthz
```

## 2. 先区分两种飞书/企业微信接入

| 需求 | 飞书 | 企业微信 |
|---|---|---|
| 定时把简报推到群里 | 群自定义机器人 Webhook | 群机器人 Webhook |
| 在聊天窗口里问 Agent | 企业自建应用 + 事件订阅 | 企业自建应用 + 接收消息 |
| 是否需要公网 HTTPS | 群推送不需要；聊天需要 | 群推送不需要；聊天需要 |
| 是否需要应用权限 | 群推送不需要 | 群推送不需要；聊天需要 |

个人微信没有官方机器人 API。这里所说的“微信聊天”实际是企业微信自建应用。

## 3. 飞书配置

### 3.1 群机器人推送

1. 在目标群中打开“设置 → 群机器人 → 添加机器人 → 自定义机器人”。
2. 复制 Webhook，填入 `FEISHU_WEBHOOK`。
3. 如果安全设置启用了“签名校验”，复制密钥填入 `FEISHU_SECRET`；否则留空。

```env
FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxx
FEISHU_SECRET=xxx
```

群机器人只负责推送，不能接收聊天消息。

### 3.2 自建应用聊天

1. 打开飞书开放平台 → 创建企业自建应用。
2. 在“添加应用能力”中启用“机器人”，然后创建并发布版本。
3. 在“权限管理”申请并开通：
   - 接收单聊消息：`im:message.p2p_msg` 或 `im:message.p2p_msg:readonly`
   - 接收群内 @ 消息：`im:message.group_at_msg` 或只读版本
   - 发送/回复消息：`im:message` 或 `im:message:send_as_bot`
4. 在“事件与回调 → 事件订阅”选择“将事件发送至开发者服务器”。
   - 请求地址：`https://<公网域名>/webhooks/feishu`
   - 订阅事件：`im.message.receive_v1`
5. 在“加密策略”中复制：
   - `Verification Token` → `FEISHU_VERIFICATION_TOKEN`
   - `Encrypt Key` → `FEISHU_ENCRYPT_KEY`（推荐开启）
6. 在“版本管理与发布”中发布应用，并把应用可用范围设置到需要聊天的用户/部门。
7. 群聊使用时，把机器人拉进群，并确认群设置允许机器人发言。

```env
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=xxx
FEISHU_VERIFICATION_TOKEN=xxx
FEISHU_ENCRYPT_KEY=xxx
```

保存回调地址时，飞书会先发送 `url_verification`。Bridge 已兼容“开启 Encrypt Key 但首次校验不带 `X-Lark-Signature`”的情况；普通加密消息仍强制验签。

### 3.3 飞书聊天用法

单聊直接发送，群聊 @ 机器人后发送：

```text
黄金 美联储降息对金价的影响？
美股 今晚关注哪些财报？
科技 本周 AI 模型发布有哪些？
```

必须以主题名或别名开头。当前主题：黄金、美股、港股、科技、国际。

## 4. 企业微信配置

### 4.1 群机器人推送

1. 在企业微信群中打开“群设置 → 群机器人 → 添加机器人”。
2. 复制 Webhook，填入 `WECOM_WEBHOOK`。

```env
WECOM_WEBHOOK=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx
```

群机器人同样只能推送。

### 4.2 自建应用聊天

1. 企业微信管理后台 → “应用管理 → 自建 → 创建应用”。
2. 记录 `CorpID`、`AgentId`、`Secret`。
3. 进入该应用 → “接收消息 → 设置 API 接收”：
   - URL：`https://<公网域名>/webhooks/wecom`
   - Token：自定义并填入 `WECOM_CALLBACK_TOKEN`
   - EncodingAESKey：生成 43 字符并填入 `WECOM_ENCODING_AES_KEY`
4. 保存时企业微信会发送 GET 校验。Bridge 会校验 `msg_signature`、解密 `echostr`，并在 1 秒内返回明文。
5. 在“应用管理 → 自建应用 → 企业可信 IP”中，加入 EKS 的 NAT Gateway/出口公网 IP。否则回复消息会报：

```text
60020 not allow to access from your ip
```

6. 在应用“可见范围”中加入需要聊天的成员。

```env
WECOM_CORP_ID=wwxxx
WECOM_AGENT_ID=1000002
WECOM_APP_SECRET=xxx
WECOM_CALLBACK_TOKEN=xxx
WECOM_ENCODING_AES_KEY=43字符
```

### 4.3 企业微信聊天用法

在“企业微信 → 工作台 → 该自建应用”中发送同样的主题消息。企业微信回复使用 Markdown 消息，单条会按 4000 字节截断。

## 5. 公网 HTTPS 回调

聊天接入必须有公网 HTTPS 域名。推荐路径：

1. 在 EKS 中安装/复用 Nginx Ingress Controller。
2. 准备域名和 TLS 证书，创建 Secret：

```bash
kubectl -n test create secret tls news-miner-tls \
  --cert=fullchain.pem --key=privkey.pem
```

3. 在 `config.env` 设置：

```env
INGRESS_ENABLED=true
INGRESS_HOST=news.example.com
INGRESS_CLASS=nginx
INGRESS_TLS_SECRET=news-miner-tls
```

4. 回调地址分别为：
   - 飞书：`https://news.example.com/webhooks/feishu`
   - 企业微信：`https://news.example.com/webhooks/wecom`

也可使用 ALB Ingress，此时把 `INGRESS_CLASS` 改为实际 class，并按集群要求补 ALB 注解。

## 6. 主题与定时任务

主题定义在 `deploy/bridge/topics.yaml`。修改后重新执行 `./deploy.sh` 即可更新 `news-miner-topics` ConfigMap。

```yaml
- slug: gold
  name: 黄金
  schedule: "30 7 * * *"
  queries: [...]
  domains: [...]
```

`schedule` 为 5 段 cron，时区由 `TZ` 控制。默认：

- 黄金：每天 07:30
- 美股：每天 08:00
- 国际：每天 08:30
- 科技：每天 09:00
- 港股：每天 17:30

手动触发：

```bash
TOKEN=$(sed -n 's/^ADMIN_TOKEN=//p' generated/secret.env)
curl -sS -X POST http://127.0.0.1:8088/api/run/gold \
  -H "X-Admin-Token: $TOKEN"
```

## 7. 常见问题

| 现象 | 排查 |
|---|---|
| 飞书保存回调 URL 失败 | 确认 `FEISHU_VERIFICATION_TOKEN`；如开启加密，确认 `FEISHU_ENCRYPT_KEY` |
| 飞书能收到事件但无回复 | 检查应用是否发布、权限是否开通、用户是否在可用范围 |
| 企业微信保存 URL 失败 | 检查 `WECOM_CALLBACK_TOKEN`、`WECOM_ENCODING_AES_KEY` 和公网 HTTPS |
| 企业微信回复 60020 | 把 EKS 出口公网 IP 加入“企业可信 IP” |
| 群推送成功但聊天无响应 | 群 webhook 与自建应用是两套配置，分别检查 |
| GPT-Researcher 报模型错误 | 检查 `DEEPSEEK_MODEL` 是否为服务端实际模型名；必要时覆盖 `GPTR_FAST_LLM` 等 |
| Pod 拉不到私有镜像 | 检查 `IMAGE_PULL_SECRET` 及 `test` 命名空间中的 Secret |

## 8. 部署安全与限制

- `config.env` 含 API Key 和应用密钥，已在 `deploy/.gitignore` 中排除；不要提交。
- `generated/secret.env` 与 `generated/auto-secrets.env` 权限为 `0600`，同样不要提交。
- 群机器人 Webhook 泄露后任何人都能发消息，应定期轮换。
- 回调接口目前只校验飞书/企业微信官方签名，不做用户白名单；如部署在更大范围，建议在 Ingress 或应用层增加 IP/用户限制。
- `deploy.sh` 会检查当前 kube context 是否为 `gx-adx-eks-ue1`，但仍建议部署前执行 `kubectl config current-context` 二次确认。
