#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在 Windows runner 上从 NODE_LINK 生成 sing-box 配置并启动本地代理。

与 Linux 版 setup_proxy.sh 保持相同的出口设置：本地监听 socks5://127.0.0.1:1080
和 http://127.0.0.1:1081，成功后将 IS_PROXY / PROXY_SERVER 写入 GITHUB_ENV。
"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from urllib.parse import unquote, urlsplit

import requests

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import socks  # noqa: F401  (PySocks，供 requests 使用 socks5h://)
except Exception:
    pass

NODE_LINK = os.environ.get("NODE_LINK", "").strip()
FALLBACK_VERSION = "1.13.16"


def append_github_env(key: str, value: str) -> None:
    path = os.environ.get("GITHUB_ENV")
    if not path:
        os.environ[key] = value
        return
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"{key}={value}\n")


def parse_host_port(host_port: str):
    host_port = host_port.strip().strip("/")
    if host_port.startswith("["):
        end = host_port.find("]")
        if end < 0:
            raise ValueError("IPv6 地址格式错误")
        host = host_port[1:end]
        rest = host_port[end + 1:]
        if not rest.startswith(":"):
            raise ValueError("缺少端口")
        return host, int(rest[1:])
    if ":" not in host_port:
        raise ValueError(f"无法解析主机端口: {host_port}")
    host, port = host_port.rsplit(":", 1)
    return host, int(port)


def query_map(query: str):
    result = {}
    for pair in (query or "").split("&"):
        if not pair:
            continue
        if "=" in pair:
            k, v = pair.split("=", 1)
        else:
            k, v = pair, ""
        result[k] = unquote(v)
    return result


def first(q, key, default=""):
    v = q.get(key)
    return v if v not in (None, "") else default


def truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true")


def parse_node(link: str):
    proto = link.split(":", 1)[0].lower()
    content = link.split("://", 1)[1] if "://" in link else link
    content = content.split("#", 1)[0]

    out = {"tag": "proxy"}
    q = {}

    if proto == "vless":
        u = urlsplit(link)
        uuid = unquote(u.username or "")
        server = u.hostname
        port = u.port or 443
        if not uuid or not server:
            raise ValueError("VLESS 链接缺少 uuid 或服务器")
        q = query_map(u.query)
        ttype = first(q, "type", "tcp")
        out_path = first(q, "path", "/").split("?", 1)[0] or "/"
        host = first(q, "host", server)
        sni = first(q, "sni", server)
        sec = first(q, "security", "none")
        fp = first(q, "fp", "chrome")
        pbk = first(q, "pbk")
        sid = first(q, "sid")
        insecure = truthy(first(q, "insecure")) or truthy(first(q, "allowInsecure"))
        out.update({
            "type": "vless",
            "server": server,
            "server_port": port,
            "uuid": uuid,
        })
        flow = first(q, "flow")
        if flow:
            out["flow"] = flow
        if ttype != "tcp":
            out["transport"] = {
                "type": ttype,
                "path": out_path,
                "headers": {"Host": host},
            }
        tls = {
            "enabled": sec in ("tls", "reality"),
            "server_name": sni,
            "insecure": insecure,
            "utls": {"enabled": True, "fingerprint": fp},
        }
        if sec == "reality":
            tls["reality"] = {"enabled": True, "public_key": pbk, "short_id": sid}
        out["tls"] = tls

    elif proto == "vmess":
        b64 = content
        mod = len(b64) % 4
        if mod == 2:
            b64 += "=="
        elif mod == 3:
            b64 += "="
        decoded = base64.b64decode(b64).decode("utf-8", errors="replace")
        data = json.loads(decoded)
        server = str(data.get("add") or "")
        port = int(data.get("port") or 443)
        uuid = str(data.get("id") or "")
        net_type = str(data.get("net") or "tcp")
        tls_mode = str(data.get("tls") or "")
        sni = str(data.get("sni") or server)
        host = str(data.get("host") or server)
        out_path = str(data.get("path") or "/").split("?", 1)[0] or "/"
        fp = str(data.get("fp") or "chrome")
        if not server or not uuid:
            raise ValueError("VMess 链接缺少服务器或 id")
        out.update({
            "type": "vmess",
            "server": server,
            "server_port": port,
            "uuid": uuid,
            "security": "auto",
            "transport": {
                "type": net_type,
                "path": out_path,
                "headers": {"Host": host},
            },
            "tls": {
                "enabled": tls_mode == "tls",
                "server_name": sni,
                "insecure": False,
                "utls": {"enabled": True, "fingerprint": fp},
            },
        })

    elif proto == "trojan":
        u = urlsplit(link)
        password = unquote(u.username or "")
        server = u.hostname
        port = u.port or 443
        if not password or not server:
            raise ValueError("Trojan 链接缺少密码或服务器")
        q = query_map(u.query)
        ttype = first(q, "type", "tcp")
        out_path = first(q, "path", "/").split("?", 1)[0] or "/"
        host = first(q, "host", server)
        sni = first(q, "sni", server)
        fp = first(q, "fp", "chrome")
        insecure = truthy(first(q, "insecure")) or truthy(first(q, "allowInsecure"))
        out.update({
            "type": "trojan",
            "server": server,
            "server_port": port,
            "password": password,
            "transport": {
                "type": ttype,
                "path": out_path,
                "headers": {"Host": host},
            },
            "tls": {
                "enabled": True,
                "server_name": sni,
                "insecure": insecure,
                "utls": {"enabled": True, "fingerprint": fp},
            },
        })

    elif proto in ("hysteria2", "hy2"):
        if "@" in content:
            auth, rest = content.split("@", 1)
        else:
            auth, rest = "", content
        if "?" in rest:
            host_part, query = rest.split("?", 1)
        else:
            host_part, query = rest, ""
        server, port = parse_host_port(host_part)
        q = query_map(query)
        obfs = first(q, "obfs")
        sni = first(q, "sni", server)
        insecure = truthy(first(q, "insecure")) or truthy(first(q, "allowInsecure"))
        out.update({
            "type": "hysteria2",
            "server": server,
            "server_port": port,
            "up_mbps": 100,
            "down_mbps": 100,
            "tls": {
                "enabled": True,
                "server_name": sni,
                "insecure": insecure,
            },
        })
        if obfs:
            out["obfs"] = {"type": "salamander", "password": obfs}
        if auth:
            out["password"] = unquote(auth)
        q["__parsed"] = "hysteria2"

    elif proto == "tuic":
        if "@" not in content:
            raise ValueError("TUIC 链接缺少 uuid@host:port")
        uuid_pass, rest = content.split("@", 1)
        uuid_pass = uuid_pass.replace("%3A", ":").replace("%3a", ":")
        if ":" in uuid_pass:
            uuid, password = uuid_pass.split(":", 1)
        else:
            uuid, password = uuid_pass, ""
        if "?" in rest:
            host_part, query = rest.split("?", 1)
        else:
            host_part, query = rest, ""
        server, port = parse_host_port(host_part)
        q = query_map(query)
        sni = first(q, "sni", server)
        insecure = truthy(first(q, "ins")) or truthy(first(q, "insecure")) or truthy(first(q, "allowInsecure"))
        alpn = first(q, "alpn")
        cc = first(q, "congestion_control", "bbr")
        out.update({
            "type": "tuic",
            "server": server,
            "server_port": port,
            "uuid": unquote(uuid),
            "congestion_control": cc,
            "udp_over_stream": True,
            "zero_rtt_handshake": False,
        })
        if password:
            out["password"] = unquote(password)
        tls = {"enabled": True, "server_name": sni, "insecure": insecure}
        if alpn:
            tls["alpn"] = [alpn]
        out["tls"] = tls
        q["__parsed"] = "tuic"

    elif proto == "anytls":
        if "@" not in content:
            raise ValueError("AnyTLS 链接缺少密码@host:port")
        password, rest = content.split("@", 1)
        if "?" in rest:
            host_part, query = rest.split("?", 1)
        else:
            host_part, query = rest, ""
        server, port = parse_host_port(host_part)
        q = query_map(query)
        sni = first(q, "sni", server)
        fp = first(q, "fp", "chrome")
        insecure = truthy(first(q, "ins")) or truthy(first(q, "insecure")) or truthy(first(q, "allowInsecure"))
        out.update({
            "type": "anytls",
            "server": server,
            "server_port": port,
            "password": unquote(password),
            "tls": {
                "enabled": True,
                "server_name": sni,
                "insecure": insecure,
                "utls": {"enabled": True, "fingerprint": fp},
            },
        })
        q["__parsed"] = "anytls"

    elif proto in ("socks5", "socks"):
        if "@" in content:
            user_pass, rest = content.split("@", 1)
        else:
            user_pass, rest = "", content
        server, port = parse_host_port(rest)
        username = password = ""
        if user_pass:
            decoded = ""
            try:
                pad = "=" * (-len(user_pass) % 4)
                decoded = base64.b64decode(user_pass + pad).decode("utf-8")
            except Exception:
                decoded = ""
            if decoded and ":" in decoded:
                username, password = decoded.split(":", 1)
            elif ":" in user_pass:
                username, password = user_pass.split(":", 1)
            else:
                username = user_pass
        out.update({
            "type": "socks",
            "server": server,
            "server_port": port,
            "version": "5",
        })
        if username:
            out["username"] = unquote(username)
        if password:
            out["password"] = unquote(password)

    else:
        raise ValueError(f"不支持的代理协议: {proto}")

    return out


def get_release_version() -> str:
    try:
        r = requests.get(
            "https://api.github.com/repos/SagerNet/sing-box/releases/latest",
            timeout=20,
        )
        r.raise_for_status()
        tag = (r.json().get("tag_name") or "").lstrip("v")
        if re.match(r"^\d+\.\d+\.\d+", tag):
            return tag.split("-")[0]
    except Exception as e:
        print(f"[WARN] 获取最新 sing-box 版本失败: {e}")
    return FALLBACK_VERSION


def download_and_extract(version: str) -> str:
    versions = [version, FALLBACK_VERSION]
    last_err = None
    for ver in dict.fromkeys(versions):
        for attempt in range(1, 4):
            try:
                url = (
                    "https://github.com/SagerNet/sing-box/releases/download/"
                    f"v{ver}/sing-box-{ver}-windows-amd64.zip"
                )
                print(f"[INFO] 下载 sing-box v{ver} (尝试 {attempt}/3)...")
                r = requests.get(url, timeout=120, stream=True)
                r.raise_for_status()
                zip_path = f"sing-box-{ver}-windows-amd64.zip"
                with open(zip_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
                with zipfile.ZipFile(zip_path) as zf:
                    exe_member = None
                    for name in zf.namelist():
                        if name.lower().endswith("sing-box.exe"):
                            exe_member = name
                            break
                    if not exe_member:
                        raise RuntimeError("压缩包中未找到 sing-box.exe")
                    with zf.open(exe_member) as src, open("sing-box.exe", "wb") as dst:
                        shutil.copyfileobj(src, dst)
                os.remove(zip_path)
                print(f"[INFO] 已提取 sing-box.exe (v{ver})")
                return ver
            except Exception as e:
                last_err = e
                print(f"[WARN] 下载/解压失败: {type(e).__name__}: {e}")
                time.sleep(3)
    raise RuntimeError(f"sing-box 下载失败: {last_err}")


def main() -> int:
    if not NODE_LINK:
        print("[INFO] 未配置 NODE_LINK，直连模式")
        append_github_env("IS_PROXY", "false")
        return 0

    try:
        outbound = parse_node(NODE_LINK)
        print(f"[INFO] 代理协议: {outbound.get('type')}")
    except Exception as e:
        print(f"[ERROR] 解析 NODE_LINK 失败: {type(e).__name__}: {e}")
        return 1

    version = get_release_version()
    print(f"[INFO] 当前使用版本: v{version}")
    try:
        download_and_extract(version)
    except Exception as e:
        print(f"[ERROR] {e}")
        return 1

    config = {
        "log": {"level": "warn"},
        "inbounds": [
            {"type": "socks", "tag": "socks-in", "listen": "127.0.0.1", "listen_port": 1080},
            {"type": "http", "tag": "http-in", "listen": "127.0.0.1", "listen_port": 1081},
        ],
        "outbounds": [outbound],
    }
    with open("sing-box-config.json", "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    print("[INFO] sing-box 配置已生成")

    subprocess.run(["taskkill", "/F", "/IM", "sing-box.exe"], capture_output=True)
    log_fp = open("sing-box.log", "wb")
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(
        [os.path.abspath("sing-box.exe"), "run", "-c", os.path.abspath("sing-box-config.json")],
        stdout=log_fp,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    with open("sing-box.pid", "w", encoding="utf-8") as f:
        f.write(str(proc.pid))
    time.sleep(5)
    if proc.poll() is not None:
        log_fp.close()
        print("[ERROR] sing-box 进程启动失败，日志:")
        try:
            print(open("sing-box.log", "r", encoding="utf-8", errors="replace").read()[-2000:])
        except Exception:
            pass
        return 1

    print("[INFO] 测试代理连接...")
    proxies = {"http": "socks5h://127.0.0.1:1080", "https": "socks5h://127.0.0.1:1080"}
    for i in range(1, 4):
        try:
            resp = requests.get("https://api.ipify.org", proxies=proxies, timeout=15)
            if resp.status_code == 200:
                print("[INFO] 代理连接成功")
                append_github_env("IS_PROXY", "true")
                append_github_env("PROXY_SERVER", "socks5://127.0.0.1:1080")
                return 0
            print(f"[WARN] 代理返回状态码: {resp.status_code}")
        except Exception as e:
            print(f"[WARN] 代理探测失败 ({i}/3): {type(e).__name__}: {str(e)[:120]}")
        time.sleep(3)

    print("[ERROR] 代理连接失败")
    try:
        log_fp.flush()
        print("---- sing-box 日志 ----")
        print(open("sing-box.log", "r", encoding="utf-8", errors="replace").read()[-3000:])
    except Exception:
        pass
    return 1


if __name__ == "__main__":
    sys.exit(main())
