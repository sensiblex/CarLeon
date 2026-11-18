"""Ручной тест сетевого взаимодействия нод CarLeon.

Запуск (ноды должны быть подняты: docker compose up -d):

    python scripts/network_manual_test.py
    python scripts/network_manual_test.py --api-key change-me
    python scripts/network_manual_test.py --skip-docker   # без остановки node-b

Скрипт только стандартной библиотеки - зависимости не нужны.
Положительные сценарии добавляют реальные блоки в цепочки (тома Docker).
"""
import argparse
import copy
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

USE_COLOR = sys.stdout.isatty()


def c(text, code):
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def green(t): return c(t, "32")
def red(t): return c(t, "31;1")
def yellow(t): return c(t, "33")
def bold(t): return c(t, "1")
def dim(t): return c(t, "2")


def short(h):
    return h[:12] + "..." + h[-8:] if h and len(h) > 24 else (h or "-")


RESULTS = []


def report(name, ok, detail=""):
    RESULTS.append((name, ok))
    mark = green("PASS") if ok else red("FAIL")
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))


def request(method, url, payload=None, api_key=None, timeout=5):
    """HTTP-запрос к API ноды. Возвращает (status_code, json|None)."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("X-API-Key", api_key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, {"detail": body[:300]}
    except (urllib.error.URLError, OSError) as e:
        return 0, {"detail": f"нет соединения: {e}"}


def api(base, path, method="GET", payload=None, api_key=None):
    return request(method, f"{base}/api/v1{path}", payload, api_key)


def section(title):
    print()
    print(bold(f"━━━ {title} ━━━"))


def get_info(base, api_key):
    status, body = api(base, "/network/info", api_key=api_key)
    if status != 200 or not body or not body.get("success"):
        return None
    return body["data"]


def get_chain(base):
    status, body = api(base, "/blockchain")
    if status != 200 or not body or not body.get("success"):
        return None
    return body["data"]["chain"]


def error_code(body):
    detail = (body or {}).get("detail")
    if isinstance(detail, dict):
        return detail.get("code")
    return None


def error_types(body):
    detail = (body or {}).get("detail")
    if isinstance(detail, dict):
        return [e.get("type") for e in detail.get("errors", [])]
    return []


def main():
    parser = argparse.ArgumentParser(description="Ручной тест сети нод CarLeon")
    parser.add_argument("--node-a", default="http://localhost:8000", help="URL Node A")
    parser.add_argument("--node-b", default="http://localhost:8001", help="URL Node B (внешний порт)")
    parser.add_argument("--peer-id", default="node-b", help="ID peer у Node A")
    parser.add_argument("--api-key", default="change-me", help="X-API-Key")
    parser.add_argument("--skip-docker", action="store_true", help="не останавливать node-b для теста peer_unreachable")
    args = parser.parse_args()

    A, B, KEY, PEER = args.node_a, args.node_b, args.api_key, args.peer_id

    print(bold("CarLeon: ручной тест сетевого взаимодействия нод"))
    print(dim(f"Node A: {A}   Node B: {B}   peer: {PEER}"))

    # ---------- Предварительная проверка ----------
    section("0. Предварительная проверка")
    info_a = get_info(A, KEY)
    info_b = get_info(B, KEY)
    if not info_a or not info_b:
        print(red("Ноды недоступны. Сначала выполните: docker compose up -d"))
        sys.exit(1)
    print(f"  Node A: id={info_a['node_id']} network={info_a['network_id']} "
          f"блоков={info_a['block_count']} height={info_a['height']} valid={info_a['valid']}")
    print(f"  Node B: id={info_b['node_id']} network={info_b['network_id']} "
          f"блоков={info_b['block_count']} height={info_b['height']} valid={info_b['valid']}")
    ok_pre = (
        info_a["node_id"] != info_b["node_id"]
        and info_a["network_id"] == info_b["network_id"]
        and info_a["genesis_hash"] == info_b["genesis_hash"]
        and info_a["valid"] and info_b["valid"]
    )
    report("Ноды доступны, сети и genesis совместимы, цепи валидны", ok_pre)
    if not ok_pre:
        print(red("  Продолжать нельзя: ноды в разном состоянии."))
        sys.exit(1)

    # ---------- Позитивный сценарий ----------
    section("1. Положительный сценарий: создать блок на A и передать на B")

    # Если B отстаёт от A (прошлые прогоны) — отправляем первый недостающий блок.
    chain_a = get_chain(A) or []
    if len(chain_a) > info_b["block_count"]:
        block = chain_a[info_b["block_count"]]
        print(f"  Node B отстаёт: отправляем существующий блок #{block['index']} "
              f"({short(block['hash'])})")
    else:
        deal_id = f"manual-test-{uuid.uuid4().hex[:8]}"
        status_code, body = api(A, "/blockchain/status", "POST",
                                {"deal_id": deal_id, "status": 4}, KEY)
        if status_code != 201:
            print(red(f"  Не удалось создать запись: {body}"))
            sys.exit(1)
        block_index = body["data"]["block_index"]
        chain_a = get_chain(A) or []
        block = chain_a[block_index]
        print(f"  Создан блок #{block['index']} на Node A: {short(block['hash'])}")
        print(f"    запись: {block['transactions'][0]['deal_id']} "
              f"status={block['transactions'][0]['status']}")

    status_code, body = api(A, f"/network/peers/{PEER}/blocks/{block['hash']}/send",
                            "POST", api_key=KEY)
    send_ok = status_code == 200 and body and body.get("success") and body["data"].get("accepted")
    receipt = (body or {}).get("data", {})
    report("POST /peers/node-b/blocks/{hash}/send принят Node B",
           send_ok, f"HTTP {status_code}, code={error_code(body)}")
    if send_ok:
        print(f"    receipt: node={receipt.get('node_id')} index={receipt.get('index')} "
              f"hash={short(receipt.get('hash'))} valid={receipt.get('validation', {}).get('valid')}")

    status_code, body = api(A, f"/network/peers/{PEER}/blocks/{block['hash']}",
                            api_key=KEY)
    got = (body or {}).get("data") or {}
    report("GET /peers/node-b/blocks/{hash} — блок получен обратно, хэш совпал",
           status_code == 200 and got.get("hash") == block["hash"],
           f"HTTP {status_code}")

    info_b2 = get_info(B, KEY)
    report("Вершина Node B обновилась до переданного блока",
           bool(info_b2) and info_b2["head_hash"] == block["hash"],
           f"head={short((info_b2 or {}).get('head_hash'))}")

    # ---------- Негативные сценарии ----------
    section("2. Негативные сценарии")

    # Свежий блок, которого у B ещё нет — для подделок.
    deal_id = f"probe-{uuid.uuid4().hex[:8]}"
    status_code, body = api(A, "/blockchain/status", "POST",
                            {"deal_id": deal_id, "status": 4}, KEY)
    chain_a = get_chain(A) or []
    fresh = chain_a[body["data"]["block_index"]]
    print(f"  Пробный блок #{fresh['index']}: {short(fresh['hash'])} (B его не получал)")

    def post_block_to_b(block, with_key=True):
        return api(B, "/network/blocks", "POST", {"block": block},
                   KEY if with_key else None)

    # 2.1 Подделка содержимого записи (status меняем, хэши не пересчитываем)
    tampered = copy.deepcopy(fresh)
    tx = tampered["transactions"][0]
    tx["status"] = (tx["status"] + 1) % 10
    status_code, body = post_block_to_b(tampered)
    types = error_types(body)
    report("Поддельная запись (status изменён, хэши старые) → 422 invalid_block",
           status_code == 422 and error_code(body) == "invalid_block"
           and "record_hash_mismatch" in types,
           f"HTTP {status_code}, errors={types}")

    info_b_before = get_info(B, KEY)

    # 2.2 Подделка previous_hash
    tampered2 = copy.deepcopy(fresh)
    tampered2["previous_hash"] = "0" * 64
    status_code, body = post_block_to_b(tampered2)
    types = error_types(body)
    report("Поддельный previous_hash → 422 invalid_block",
           status_code == 422 and error_code(body) == "invalid_block"
           and "previous_hash_mismatch" in types,
           f"HTTP {status_code}, errors={types}")

    # 2.3 Поддельный index
    tampered3 = copy.deepcopy(fresh)
    tampered3["index"] = tampered3["index"] + 5
    status_code, body = post_block_to_b(tampered3)
    types = error_types(body)
    report("Поддельный index → 422 invalid_block",
           status_code == 422 and error_code(body) == "invalid_block"
           and "index_mismatch" in types,
           f"HTTP {status_code}, errors={types}")

    # 2.4 Цепь B не изменилась после всех подделок
    info_b_after = get_info(B, KEY)
    unchanged = (info_b_before and info_b_after
                 and info_b_before["block_count"] == info_b_after["block_count"]
                 and info_b_before["head_hash"] == info_b_after["head_hash"])
    report("Цепь Node B не изменилась после отклонённых блоков", bool(unchanged))

    # 2.5 Запрос без API-ключа
    status_code, _ = post_block_to_b(tampered, with_key=False)
    report("POST /blocks без X-API-Key → 401", status_code == 401,
           f"HTTP {status_code}")

    # 2.6 Повторная передача уже принятого блока
    status_code, body = api(A, f"/network/peers/{PEER}/blocks/{block['hash']}/send",
                            "POST", api_key=KEY)
    report("Повторная отправка того же блока → 422 block_already_present",
           status_code == 422 and error_code(body) == "block_already_present",
           f"HTTP {status_code}, code={error_code(body)}")

    # 2.7 Несуществующий peer
    status_code, body = api(A, "/network/peers/no-such-node/info", api_key=KEY)
    report("Запрос к неизвестному peer → 404 unknown_peer",
           status_code == 404 and error_code(body) == "unknown_peer",
           f"HTTP {status_code}, code={error_code(body)}")

    # ---------- Недоступность peer ----------
    if not args.skip_docker and shutil.which("docker"):
        section("3. Peer недоступен (docker stop node-b)")
        try:
            subprocess.run(["docker", "stop", "carleon-node-b"],
                           capture_output=True, timeout=30)
            time.sleep(1)
            status_code, body = api(A, "/network/peers", api_key=KEY)
            peers = (body or {}).get("data") or []
            peer = next((p for p in peers if p.get("peer_id") == PEER), {})
            err = peer.get("error") or {}
            report("Остановленная нода → reachable=false, peer_unreachable",
                   status_code == 200 and peer.get("reachable") is False
                   and (err.get("code") if isinstance(err, dict) else None) == "peer_unreachable",
                   f"reachable={peer.get('reachable')}")
        finally:
            subprocess.run(["docker", "start", "carleon-node-b"],
                           capture_output=True, timeout=30)
            # ждём, пока B снова ответит
            for _ in range(30):
                if get_info(B, KEY):
                    break
                time.sleep(1)
            print(dim("  node-b перезапущена, ждём healthy..."))
    else:
        section("3. Peer недоступен — пропущено (--skip-docker или нет docker)")
        print(dim("  Вручную: docker stop carleon-node-b, затем GET /api/v1/network/peers на Node A"))

    # ---------- Итог ----------
    section("Итог")
    passed = sum(1 for _, ok in RESULTS if ok)
    for name, ok in RESULTS:
        print(f"  {green('PASS') if ok else red('FAIL')}  {name}")
    print()
    if passed == len(RESULTS):
        print(green(bold(f"Все проверки пройдены: {passed}/{len(RESULTS)}")))
    else:
        print(red(bold(f"Есть провалы: {passed}/{len(RESULTS)}")))
        sys.exit(1)


if __name__ == "__main__":
    main()
