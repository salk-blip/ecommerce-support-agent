"""Start the local web app, gateway, and separate commerce service."""

import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from uuid import uuid4
from pathlib import Path
from urllib.parse import quote

import httpx
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
DEMO_PASSWORD = "commerce-demo-local-2026"


def settings(data_dir, business_port, demo, *, demo_model=False, sqlite=False):
    data_dir.mkdir(parents=True, exist_ok=True)
    secret_path = data_dir / "local-credentials.json"
    if not secret_path.exists():
        try:
            with secret_path.open("x", encoding="utf-8") as file:
                json.dump({key: secrets.token_urlsafe(48) for key in ("JWT_SECRET_KEY", "COMMERCE_SERVICE_KEY")}, file)
        except FileExistsError:
            pass
    private = json.loads(secret_path.read_text(encoding="utf-8"))
    config = dotenv_values(ROOT / ".env")
    env = os.environ.copy()
    for key in ("COMMERCE_INTENT_MODEL", "COMMERCE_RERANKER_PATH", "COMMERCE_CACHE_SIZE", "COMMERCE_CACHE_TTL",
                "LLM_INPUT_PRICE_PER_MILLION", "LLM_OUTPUT_PRICE_PER_MILLION"):
        if config.get(key) and key not in env:
            env[key] = config[key]
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_PROVIDER", "APP_LOG_FILE"):
        if demo and not demo_model:
            env.pop(key, None)
        elif config.get(key) and key not in env:
            env[key] = config[key]
    env.update(private, APP_ISOLATED="true", PYTHON_DOTENV_DISABLED="1", PYTHONDONTWRITEBYTECODE="1",
               APP_DB_PATH=str(data_dir / "support.db"), COMMERCE_DB_PATH=str(data_dir / "commerce.db"),
               COMMERCE_URL=f"http://127.0.0.1:{business_port}", RATE_LIMIT_ENABLED="true",
               COMMERCE_RETURN_DAYS="15" if demo else (config.get("COMMERCE_RETURN_DAYS") or "15"))
    env.setdefault("APP_LOG_FILE", str(data_dir / "runtime.log"))
    if sqlite:
        env.pop("APP_DATABASE_URL", None)
        env.pop("COMMERCE_DATABASE_URL", None)
    else:
        prefix = "DEMO_" if demo else ""
        password = env.get("MYSQL_PASSWORD") or config.get("MYSQL_PASSWORD")
        port = env.get("MYSQL_HOST_PORT") or config.get("MYSQL_HOST_PORT") or "13306"
        for name, schema in (("APP_DATABASE_URL", "support"), ("COMMERCE_DATABASE_URL", "business")):
            url = env.get(prefix + name) or config.get(prefix + name)
            if not url and password:
                suffix = "_demo" if demo else ""
                url = f"mysql+pymysql://ecommerce:{quote(password, safe='')}@127.0.0.1:{port}/ecommerce_{schema}{suffix}"
            if not url:
                raise SystemExit("请配置 MySQL 连接或 MYSQL_PASSWORD，并启动 MySQL。离线开发可指定 --sqlite。")
            env[name] = url
    return env


def users(env, *, demo, new_admin):
    if not demo and not new_admin:
        return
    sys.path.insert(0, str(ROOT))
    os.environ.update(env)
    import auth
    auth.init_auth_db()
    if new_admin:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{2,50}", new_admin):
            raise SystemExit("运营用户名须为 2 至 50 位英文字母、数字、点、下划线或连字符。")
        password = getpass.getpass(f"为 {new_admin} 设置密码（至少 8 个字符）：")
        auth.create_admin_user(new_admin, password)
    if demo:
        for name, create in (("demo-ops", auth.create_admin_user), ("demo-buyer", auth.register_user)):
            if not auth.authenticate_user(name, DEMO_PASSWORD):
                create(name, DEMO_PASSWORD)


def wait_ready(url, process):
    with httpx.Client(timeout=1, trust_env=False) as client:
        for _ in range(120):
            if process.poll() is not None:
                raise SystemExit(f"服务退出（{process.returncode}）：{url}")
            try:
                if client.get(url).is_success:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise SystemExit(f"服务启动超时：{url}")


def seed(url):
    with httpx.Client(base_url=url, timeout=5, trust_env=False) as client:
        login = client.post("/auth/login", data={"username": "demo-ops", "password": DEMO_PASSWORD})
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        existing = client.get("/ops/orders").raise_for_status().json()
        already_seeded = any(order["owner"] == "demo-buyer" for order in existing)
        for sku, name, category, price in (
            ("SHIRT-01", "棉质衬衫", "服饰", 12900),
            ("LIP-01", "润色唇膏", "美妆", 9800),
            ("KETTLE-01", "智能电热水壶", "家电", 19900),
        ):
            client.put("/ops/products", json={"sku": sku, "name": name, "category": category,
                                             "price_cents": price}).raise_for_status()
            current = next(p for p in client.get("/ops/products").raise_for_status().json() if p["sku"] == sku)
            if not current["stock_initialized"]:
                client.put(f"/ops/products/{sku}/stock", headers={"Idempotency-Key": uuid4().hex},
                           json={"on_hand": 20, "expected_version": 0, "reason": "模拟期初库存"}).raise_for_status()
        if already_seeded:
            return
        for sku, status in (("SHIRT-01", "delivered"), ("LIP-01", "in_transit"), ("KETTLE-01", None)):
            order = client.post("/ops/orders", json={"owner": "demo-buyer", "items": [{"sku": sku, "quantity": 1}]})
            order.raise_for_status()
            if status:
                record = order.json()
                client.post(f"/ops/orders/{record['id']}/events",
                            json={"action": "pick", "expected_version": record["version"]}).raise_for_status()
                for step in ["shipped", "in_transit", "delivered"][:["shipped", "in_transit", "delivered"].index(status) + 1]:
                    client.post(f"/ops/orders/{record['id']}/tracking", json={
                        "carrier": "演示快递", "tracking_number": f"DEMO-{sku}", "status": step,
                        "note": "演示物流记录",
                    }).raise_for_status()


def seed_automation(api, business, simulator, env):
    actor = {"X-Commerce-Key": env["COMMERCE_SERVICE_KEY"], "X-Support-Role": "admin",
             "X-Support-User": "demo-ops"}
    provider_headers = {"X-Simulator-Key": env["COMMERCE_SIMULATOR_KEY"]}
    with httpx.Client(timeout=5, trust_env=False) as http:
        login = http.post(api + "/auth/login", data={"username": "demo-ops", "password": DEMO_PASSWORD})
        token = login.raise_for_status().json()["access_token"]
        ops = {"Authorization": f"Bearer {token}"}
        examples = (
            ("AUTO-REFUND", "自动仅退款示例", "家电", 5800, None, "AUTO-REFUND"),
            ("AUTO-RETURN", "自动退货退款示例", "美妆", 7900, "delivered", "AUTO-RETURN"),
            ("AUTO-SHIRT-M", "自动换货示例 · M", "服饰", 9900, "delivered", "AUTO-SHIRT"),
            ("AUTO-SHIRT-L", "自动换货替换品 · L", "服饰", 9900, None, "AUTO-SHIRT"),
            ("AUTO-SHIRT-EDIT", "未发货规格修改示例 · M", "服饰", 9900, None, "AUTO-SHIRT"),
        )
        for sku, name, category, amount, _, family in examples:
            http.put(api + "/ops/products", headers=ops, json={
                "sku": sku, "name": name, "category": category, "price_cents": amount,
                "spu": family, "size": "L" if sku.endswith("-L") else "M" if family == "AUTO-SHIRT" else "",
            }).raise_for_status()
            http.put(business + "/internal/v1/simulator/stock", headers=actor,
                     json={"sku": sku, "family": family, "available": 5}).raise_for_status()
        for sku, _, _, amount, shipped, _ in (*examples[:3], *examples[4:]):
            key = hashlib.md5(f"commerce-demo-automation:{sku}".encode(), usedforsecurity=False).hexdigest()
            order = http.post(api + "/ops/orders", headers=ops | {"Idempotency-Key": key},
                              json={"owner": "demo-buyer", "items": [{"sku": sku, "quantity": 1}]}).raise_for_status().json()
            if shipped and order["status"] == "paid":
                http.post(api + f"/ops/orders/{order['id']}/events", headers=ops,
                          json={"action": "pick", "expected_version": order["version"]}).raise_for_status()
                for step in ["shipped", "in_transit", "delivered"][:["shipped", "in_transit", "delivered"].index(shipped) + 1]:
                    http.post(api + f"/ops/orders/{order['id']}/tracking", headers=ops, json={
                        "carrier": "演示快递", "tracking_number": f"DEMO-{sku}", "status": step,
                    }).raise_for_status()
            payment = {"order_id": order["id"], "reference": f"DEMO-PAYMENT-{order['id']}", "amount_cents": amount}
            http.put(simulator + "/payments", headers=provider_headers, json=payment).raise_for_status()
            http.put(business + "/internal/v1/simulator/payments", headers=actor, json=payment).raise_for_status()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="使用单独的演示库并录入三笔示例订单")
    parser.add_argument("--admin", help="首次运行时创建运营账号，密码通过交互输入")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--port", type=int, default=18180)
    parser.add_argument("--api-port", type=int, default=18181)
    parser.add_argument("--business-port", type=int, default=18182)
    parser.add_argument("--simulator-port", type=int, default=18183)
    parser.add_argument("--scheduled-eval", action="store_true", help="启用每周隔离评测")
    parser.add_argument("--vector", action="store_true", help="连接已建索引的本地 Chroma 服务")
    parser.add_argument("--demo-model", action="store_true", help="显式允许演示对话使用配置的模型服务")
    parser.add_argument("--sqlite", action="store_true", help="离线开发时显式使用 SQLite")
    parser.add_argument("--no-frontend", action="store_true")
    args = parser.parse_args()
    if args.demo_model and not args.demo:
        parser.error("--demo-model 仅与 --demo 一起使用")
    ports = (args.port, args.api_port, args.business_port, args.simulator_port)
    if any(not 1024 <= port <= 65535 for port in ports) or len(set(ports)) != len(ports):
        parser.error("服务端口须互不相同，且在 1024 至 65535 之间")
    data_dir = (args.data_dir or ROOT / ("data-demo" if args.demo else "data")).resolve()
    # A launcher invocation never opens the original IT project.
    if data_dir.is_relative_to(Path(r"D:\enterprise-support-agent").resolve()):
        parser.error("请为电商版选择独立的数据目录")
    if args.demo:
        marker = data_dir / ".commerce-demo"
        if (data_dir != (ROOT / "data-demo").resolve() and not marker.exists()
                and data_dir.exists() and any(data_dir.iterdir())):
            parser.error("自定义演示目录必须为空，或已由演示启动器初始化")
        data_dir.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)
    elif (data_dir / ".commerce-demo").exists() or data_dir == (ROOT / "data-demo").resolve():
        parser.error("业务模式需使用独立的非演示数据目录")
    env = settings(data_dir, args.business_port, args.demo, demo_model=args.demo_model, sqlite=args.sqlite)
    business = f"http://127.0.0.1:{args.business_port}"
    simulator = f"http://127.0.0.1:{args.simulator_port}"
    if args.demo:
        master = env["COMMERCE_SERVICE_KEY"].encode()
        env.update(
            COMMERCE_AUTOMATION="mock", COMMERCE_SIMULATOR_URL=simulator,
            COMMERCE_SIMULATOR_KEY=hmac.digest(master, b"simulator", "sha256").hex(),
            COMMERCE_CALLBACK_SECRET=hmac.digest(master, b"callback", "sha256").hex(),
            COMMERCE_SIMULATOR_DB=str(data_dir / "simulator.db"),
            COMMERCE_CALLBACK_URL=business + "/internal/v1/provider-events",
        )
    if args.vector:
        env.setdefault("COMMERCE_CHROMA_URL", "http://127.0.0.1:18184")
        env.setdefault("COMMERCE_EMBED_CACHE", str(ROOT / "data-vector" / "models"))
        env.setdefault("COMMERCE_KNOWLEDGE_MANIFEST", str(ROOT / "data-vector" / "index" / "current.json"))
    users(env, demo=args.demo, new_admin=args.admin)
    api = f"http://127.0.0.1:{args.api_port}"
    processes = []

    def launch(module, port, factory=False):
        command = [sys.executable, "-B", "-m", "uvicorn", module, "--host", "127.0.0.1",
                   "--port", str(port), "--no-access-log"]
        if factory:
            command.append("--factory")
        proc = subprocess.Popen(command, cwd=ROOT, env=env)
        processes.append(proc)
        wait_ready(f"http://127.0.0.1:{port}/health/ready", proc)

    try:
        if args.demo:
            launch("commerce_simulator:from_environment", args.simulator_port, factory=True)
        launch("commerce_service:from_environment", args.business_port, factory=True)
        launch("api:app", args.api_port)
        if args.demo:
            seed(api)
            seed_automation(api, business, simulator, env)
            print(f"演示账号 demo-buyer / demo-ops，密码 {DEMO_PASSWORD}", flush=True)
        if not args.no_frontend:
            node = shutil.which("node")
            vite = ROOT / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"
            if not node or not vite.is_file():
                raise SystemExit("请先在 frontend 目录运行 npm ci。")
            frontend_env = {key: value for key, value in env.items()
                            if key not in {"JWT_SECRET_KEY", "COMMERCE_SERVICE_KEY", "LLM_API_KEY",
                                           "COMMERCE_SIMULATOR_KEY", "COMMERCE_CALLBACK_SECRET",
                                           "APP_DATABASE_URL", "COMMERCE_DATABASE_URL", "MYSQL_PASSWORD",
                                           "MYSQL_ROOT_PASSWORD", "DEMO_APP_DATABASE_URL", "DEMO_COMMERCE_DATABASE_URL"}}
            proc = subprocess.Popen([node, str(vite), "--port", str(args.port)],
                                    cwd=ROOT / "frontend", env=frontend_env | {"API_PROXY_TARGET": api})
            processes.append(proc)
            wait_ready(f"http://127.0.0.1:{args.port}/", proc)
            print(f"客服工作台 http://127.0.0.1:{args.port}", flush=True)
        if args.scheduled_eval:
            command = [sys.executable, "scripts/schedule_evaluation.py", "--output", str(data_dir / "weekly-evaluation")]
            if args.vector:
                command.append("--hybrid")
            processes.append(subprocess.Popen(command, cwd=ROOT, env=env))
        print(f"客服 API {api}/docs", flush=True)
        while all(proc.poll() is None for proc in processes):
            time.sleep(0.3)
        raise SystemExit("有服务已退出。请查看上方日志。")
    except KeyboardInterrupt:
        pass
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
        for proc in reversed(processes):
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    main()
