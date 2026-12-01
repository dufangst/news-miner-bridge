# News Miner

按主题定时检索新闻、抓取原文、用 DeepSeek 生成带引用的简报，并推送到飞书/企业微信群；同时支持通过飞书/企业微信自建应用与 Agent 聊天。

## 架构

```text
cron topic
  -> SearXNG 发现候选新闻
  -> 域名 allow/deny 过滤
  -> Crawl4AI 抓取正文
  -> SQLite + JSON 证据快照
  -> GPT-Researcher + DeepSeek 起草
  -> 引用/数字/域名核验
  -> 飞书/企业微信群 Webhook 推送
  -> 飞书/企业微信自建应用回调聊天
```

GPT-Researcher 只负责起草。Bridge 会把抓取到的原文保存为证据，并核验引用编号、数字和来源域名；核验失败时输出降级简报，而不是静默接受模型生成内容。

## 快速开始

### 本地 Docker Compose

```bash
cd deploy
cp .env.example .env
# 填写 DEEPSEEK_API_KEY，以及需要启用的推送/聊天凭据
docker compose up -d
```

### EKS

见 [k8s/README.md](k8s/README.md)。

## 主题

编辑 `bridge/topics.yaml`。当前包含黄金、美股、港股、科技、国际五个主题；每个主题可配置检索词、白名单域名、排除域名、时间窗口、维度与写作要求。

## 推送与聊天

- 群机器人 Webhook：只推送，不需要公网回调。
- 飞书/企业微信自建应用：支持聊天，需要公网 HTTPS 回调；企业微信还需要配置企业可信 IP。
- 个人微信没有官方机器人 API，实际接入为企业微信。

详细配置见 [k8s/README.md](k8s/README.md) 的“飞书配置”和“企业微信配置”。

## 验证

```bash
cd ..
.venv/bin/python -m pytest deploy/tests -q
PYTHONPYCACHEPREFIX=/private/tmp/mynews-pyc .venv/bin/python -m py_compile deploy/bridge/news_bridge/*.py deploy/k8s/render.py
cd deploy/k8s && python3 render.py config.env && kubectl kustomize . >/dev/null
```
