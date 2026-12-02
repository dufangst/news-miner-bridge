#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import hashlib
from pathlib import Path


ROOT = Path(__file__).resolve().parent
GENERATED = ROOT / "generated"

CONFIG_KEYS = {
    "NAMESPACE",
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_MODEL",
    "TZ",
    "SCHEDULER_ENABLED",
    "PUSH_CHANNELS",
    "MAX_ARTICLES_PER_RUN",
    "MAX_SEARCH_RESULTS",
    "ARTICLE_WINDOW_HOURS",
    "MIN_INDEPENDENT_DOMAINS",
    "REPORT_MAX_BYTES",
    "GPTR_MAX_RESULTS",
    "GPTR_MAX_URLS",
    "GPTR_TOTAL_WORDS",
    "GPTR_TIMEOUT_SECONDS",
    "GPTR_FAST_LLM",
    "GPTR_SMART_LLM",
    "GPTR_STRATEGIC_LLM",
    "GPTR_FAST_TOKEN_LIMIT",
    "GPTR_SMART_TOKEN_LIMIT",
    "GPTR_STRATEGIC_TOKEN_LIMIT",
    "GPTR_LLM_TIMEOUT",
    "DRAFT_MAX_TOKENS",
    "DRAFT_TIMEOUT_SECONDS",
    "PUBLIC_BASE_PATH",
    "CHAT_ASYNC_AFTER_SECONDS",
    "CHAT_MAX_TOKENS",
}

SECRET_KEYS = {
    "DEEPSEEK_API_KEY",
    "SEARXNG_SECRET",
    "CRAWL4AI_API_TOKEN",
    "ADMIN_TOKEN",
    "FEISHU_WEBHOOK",
    "FEISHU_SECRET",
    "FEISHU_APP_ID",
    "FEISHU_APP_SECRET",
    "FEISHU_VERIFICATION_TOKEN",
    "FEISHU_ENCRYPT_KEY",
    "WECOM_WEBHOOK",
    "WECOM_CORP_ID",
    "WECOM_AGENT_ID",
    "WECOM_APP_SECRET",
    "WECOM_CALLBACK_TOKEN",
    "WECOM_ENCODING_AES_KEY",
}

AUTO_SECRETS = {
    "SEARXNG_SECRET": lambda: secrets.token_hex(32),
    "CRAWL4AI_API_TOKEN": lambda: secrets.token_hex(32),
    "ADMIN_TOKEN": lambda: secrets.token_urlsafe(32),
}

REQUIRED = ["DEEPSEEK_API_KEY"]


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        if "=" not in line:
            raise SystemExit(f"invalid line in {path.name}: {raw_line}")
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key.strip()] = value
    return values


def env_file(entries: dict[str, str]) -> str:
    lines = []
    for key, value in entries.items():
        if "\n" in value or "\r" in value:
            raise SystemExit(f"{key} must be a single line")
        if value == "":
            continue
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "config.env"
    if not source.exists():
        raise SystemExit(f"missing {source}; copy config.env.example to config.env first")
    values = parse_env(source)
    missing = [key for key in REQUIRED if not values.get(key)]
    if missing:
        raise SystemExit(f"missing required values: {', '.join(missing)}")
    GENERATED.mkdir(exist_ok=True)
    auto_secrets_path = GENERATED / "auto-secrets.env"
    generated_values = parse_env(auto_secrets_path) if auto_secrets_path.exists() else {}
    for key, factory in AUTO_SECRETS.items():
        if values.get(key):
            continue
        if generated_values.get(key):
            values[key] = generated_values[key]
            continue
        values[key] = factory()
        generated_values[key] = values[key]
        print(f"generated {key}")
    (GENERATED / "auto-secrets.env").write_text(env_file(generated_values), encoding="utf-8")
    os.chmod(GENERATED / "auto-secrets.env", 0o600)

    push_enabled = bool(values.get("FEISHU_WEBHOOK") or values.get("WECOM_WEBHOOK"))
    chat_enabled = bool(values.get("FEISHU_APP_ID") or values.get("WECOM_CORP_ID"))
    if not push_enabled and not chat_enabled:
        print("warning: no push webhook and no chat app configured; reports will only be stored", file=sys.stderr)
    feishu_required = ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_VERIFICATION_TOKEN")
    if any(values.get(key) for key in feishu_required + ("FEISHU_ENCRYPT_KEY",)) and not all(
        values.get(key) for key in feishu_required
    ):
        print("warning: incomplete Feishu chat configuration", file=sys.stderr)
    if values.get("WECOM_CORP_ID") and not all(
        values.get(key) for key in ("WECOM_AGENT_ID", "WECOM_APP_SECRET", "WECOM_CALLBACK_TOKEN", "WECOM_ENCODING_AES_KEY")
    ):
        print("warning: incomplete WeCom chat configuration", file=sys.stderr)

    config = {key: values.get(key, "") for key in sorted(CONFIG_KEYS)}
    config.setdefault("NAMESPACE", "test")
    config["DEEPSEEK_BASE_URL"] = config.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com"
    config["DEEPSEEK_MODEL"] = config.get("DEEPSEEK_MODEL") or "deepseek-flash"
    model = config["DEEPSEEK_MODEL"]
    config["GPTR_FAST_LLM"] = config.get("GPTR_FAST_LLM") or f"openai:{model}"
    config["GPTR_SMART_LLM"] = config.get("GPTR_SMART_LLM") or f"openai:{model}"
    config["GPTR_STRATEGIC_LLM"] = config.get("GPTR_STRATEGIC_LLM") or f"openai:{model}"
    config["GPTR_FAST_TOKEN_LIMIT"] = config.get("GPTR_FAST_TOKEN_LIMIT") or "32000"
    config["GPTR_SMART_TOKEN_LIMIT"] = config.get("GPTR_SMART_TOKEN_LIMIT") or "64000"
    config["GPTR_STRATEGIC_TOKEN_LIMIT"] = config.get("GPTR_STRATEGIC_TOKEN_LIMIT") or "64000"
    config["GPTR_LLM_TIMEOUT"] = config.get("GPTR_LLM_TIMEOUT") or "600"
    config["DRAFT_MAX_TOKENS"] = config.get("DRAFT_MAX_TOKENS") or "32000"
    config["DRAFT_TIMEOUT_SECONDS"] = config.get("DRAFT_TIMEOUT_SECONDS") or "300"
    secrets_out = {key: values.get(key, "") for key in sorted(SECRET_KEYS)}
    (GENERATED / "configmap.env").write_text(env_file(config), encoding="utf-8")
    (GENERATED / "secret.env").write_text(env_file(secrets_out), encoding="utf-8")
    os.chmod(GENERATED / "secret.env", 0o600)
    shutil.copyfile(ROOT.parent / "bridge" / "topics.yaml", GENERATED / "topics.yaml")

    namespace = values.get("NAMESPACE") or "test"
    image_prefix = values.get("IMAGE_PREFIX") or "ghcr.io/your-org/news-miner"
    image_tag = values.get("IMAGE_TAG") or "0.1.0"
    host = values.get("INGRESS_HOST") or "news.example.com"
    ingress_enabled = values.get("INGRESS_ENABLED", "false").lower() == "true"
    ingress_path = values.get("INGRESS_PATH") or "/"
    alb_group = values.get("INGRESS_ALB_GROUP") or ""
    alb_cert = values.get("INGRESS_ALB_CERT_ARN") or ""
    alb_group_order = values.get("INGRESS_ALB_GROUP_ORDER") or ""

    kustomization = ROOT / "kustomization.yaml"
    text = kustomization.read_text(encoding="utf-8")
    text = re.sub(r"^namespace: .*$", f"namespace: {namespace}", text, flags=re.M)
    text = re.sub(
        r"  - name: news-miner-bridge\n    newName: .*\n    newTag: .*",
        f"  - name: news-miner-bridge\n    newName: {image_prefix}\n    newTag: \"{image_tag}\"",
        text,
    )
    text = re.sub(r"^  - (?:generated/)?ingress\.yaml\n", "", text, flags=re.M)
    if ingress_enabled:
        text = re.sub(r"^(resources:\n)", r"\1  - generated/ingress.yaml\n", text, count=1, flags=re.M)
    kustomization.write_text(text, encoding="utf-8")

    pull_secret = values.get("IMAGE_PULL_SECRET", "")
    for filename, deployment in (
        ("image-pull-bridge.yaml", "bridge"),
        ("image-pull-gptr.yaml", "gpt-researcher"),
    ):
        patch = (
            "apiVersion: apps/v1\n"
            "kind: Deployment\n"
            "metadata:\n"
            f"  name: {deployment}\n"
        )
        if pull_secret:
            patch += (
                "spec:\n"
                "  template:\n"
                "    spec:\n"
                "      imagePullSecrets:\n"
                f"        - name: {pull_secret}\n"
            )
        else:
            patch += "spec: {}\n"
        (GENERATED / filename).write_text(patch, encoding="utf-8")

    ingress_template = (ROOT / "ingress.yaml.tpl").read_text(encoding="utf-8")
    annotations = ""
    if alb_cert:
        annotations = (
            "alb.ingress.kubernetes.io/scheme: internet-facing\n"
            "alb.ingress.kubernetes.io/target-type: instance\n"
            'alb.ingress.kubernetes.io/listen-ports: \'[{"HTTP": 80}, {"HTTPS": 443}]\'\n'
            "alb.ingress.kubernetes.io/ssl-policy: ELBSecurityPolicy-TLS13-1-2-2021-06\n"
            f"alb.ingress.kubernetes.io/certificate-arn: {alb_cert}\n"
        )
        if alb_group:
            annotations += f"alb.ingress.kubernetes.io/group.name: {alb_group}\n"
        if alb_group_order:
            annotations += f"alb.ingress.kubernetes.io/group.order: \"{alb_group_order}\"\n"
        tls = ""
    else:
        tls = ""
        if values.get("INGRESS_TLS_SECRET"):
            tls = (
                "  tls:\n"
                f"    - hosts: [{host}]\n"
                f"      secretName: {values['INGRESS_TLS_SECRET']}\n"
            )
    ingress_text = (
        ingress_template.replace("__INGRESS_CLASS__", values.get("INGRESS_CLASS") or "nginx")
        .replace("__INGRESS_HOST__", host)
        .replace("__INGRESS_PATH__", ingress_path)
        .replace("    __INGRESS_ANNOTATIONS__\n", "".join(f"    {line}\n" for line in annotations.splitlines()))
        .replace("__INGRESS_TLS__", tls)
    )
    (GENERATED / "ingress.yaml").write_text(ingress_text, encoding="utf-8")

    config_bytes = (GENERATED / "configmap.env").read_bytes()
    secret_bytes = (GENERATED / "secret.env").read_bytes()
    topics_bytes = (GENERATED / "topics.yaml").read_bytes()
    checksum = hashlib.sha256(
        config_bytes + b"\0" + secret_bytes + b"\0" + topics_bytes
    ).hexdigest()[:16]
    bridge_manifest = ROOT / "bridge.yaml"
    bridge_text = bridge_manifest.read_text(encoding="utf-8")
    bridge_text = re.sub(
        r'checksum/config: "[^"]*"',
        f'checksum/config: "{checksum}"',
        bridge_text,
    )
    bridge_manifest.write_text(bridge_text, encoding="utf-8")

    if shutil.which("kubectl"):
        result = subprocess.run(
            ["kubectl", "kustomize", str(ROOT)],
            text=True,
            capture_output=True,
        )
        if result.returncode != 0:
            print(result.stderr, file=sys.stderr)
            return result.returncode
        (GENERATED / "rendered.yaml").write_text(result.stdout, encoding="utf-8")
        print(f"rendered {GENERATED / 'rendered.yaml'}")
    print(f"namespace={namespace} image={image_prefix}:{image_tag} ingress={ingress_enabled}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
