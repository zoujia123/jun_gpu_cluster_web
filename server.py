# -*- coding: utf-8 -*-
"""
GPU 控制台 —— 只在本机运行的网页，用来管理个人目录、提交 Slurm 作业、
查看 GPU 状态和存储配额。所有集群操作都通过 SSH 完成。

启动：
    python server.py
然后浏览器访问 http://127.0.0.1:8765/

每个人的集群账号、私钥和个人目录都放在本地的 config.json 里，
该文件已被 .gitignore 排除，不会进入仓库。请参考 README.md 配置。

只用 Python 标准库，不需要 pip install。
"""

import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

# --------------------------------------------------------------------------
# 本地配置：每个人的账号、私钥和目录都放在被 Git 忽略的 config.json 里
# --------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
JOBS_FILE = os.path.join(HERE, "jobs.json")
UI_FILE = os.path.join(HERE, "ui.html")
PORT_FILE = os.path.join(HERE, "server.port")
PID_FILE = os.path.join(HERE, "server.pid")
CONFIG_PATH = os.environ.get("GPU_CONSOLE_CONFIG") or os.path.join(HERE, "config.json")

HOST = ""
SSH_PORT = 22
RUSER = ""
SSH_EXE = "ssh"
KEY = ""
ROOT = "/"
IMAGES_DIR = ""
DEFAULT_IMAGE = ""
DEFAULT_PY = ""
PARTITION = ""
DATASET_DIR = ""
SHARED_STORAGE = "/mnt/jfs"
PASSPHRASE_FILE = ""
LOCAL_PORT = 8765

_jobs_lock = threading.Lock()
_SERVER = None          # 供 /api/shutdown 调用 httpd.shutdown()


class ConfigError(Exception):
    """配置文件缺失或内容不合法。"""


def _cfg_text(cfg, key, default=""):
    value = cfg.get(key, default)
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ConfigError("配置项 %s 必须是字符串或数字" % key)
    text = str(value).strip()
    if "\n" in text or "\r" in text:
        raise ConfigError("配置项 %s 不能包含换行" % key)
    return text


def _expand_local(path):
    return os.path.expandvars(os.path.expanduser(path))


def load_config(path=None):
    """读取并校验本地 config.json；只返回本地连接配置，不读取任何口令文件。"""
    path = path or CONFIG_PATH
    if not os.path.isfile(path):
        raise ConfigError(
            "找不到配置文件：%s\n"
            "请把 config.example.json 复制为 config.json，并按 README 填写。" % path
        )
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ConfigError("读取配置失败：%s\n%s" % (path, exc)) from exc
    if not isinstance(cfg, dict):
        raise ConfigError("config.json 的最外层必须是一个 JSON 对象")

    required = ("host", "user", "ssh_key", "remote_root")
    missing = [key for key in required if not _cfg_text(cfg, key)]
    if missing:
        raise ConfigError("config.json 缺少必填项：%s" % ", ".join(missing))

    host = _cfg_text(cfg, "host")
    user = _cfg_text(cfg, "user")
    if any(ch.isspace() for ch in host):
        raise ConfigError("host 不能包含空白字符")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", user):
        raise ConfigError("user 只能包含字母、数字、点、下划线和连字符")
    ssh_key = _expand_local(_cfg_text(cfg, "ssh_key"))
    ssh_exe = _expand_local(_cfg_text(cfg, "ssh_exe") or "ssh")

    try:
        ssh_port = int(cfg.get("ssh_port", 22))
        local_port = int(cfg.get("port", 8765))
    except (TypeError, ValueError) as exc:
        raise ConfigError("ssh_port 和 port 必须是整数") from exc
    if not 1 <= ssh_port <= 65535:
        raise ConfigError("ssh_port 必须在 1-65535 之间")
    if not 1 <= local_port <= 65535:
        raise ConfigError("port 必须在 1-65535 之间")

    remote_root = posixpath.normpath(_cfg_text(cfg, "remote_root"))
    if not remote_root.startswith("/") or remote_root == "/":
        raise ConfigError("remote_root 必须是以 / 开头的远程目录，且不能是 /")

    images_dir = _cfg_text(cfg, "images_dir") or "/mnt/jfs/shared/container-images"
    images_dir = posixpath.normpath(images_dir)
    if not images_dir.startswith("/"):
        raise ConfigError("images_dir 必须是以 / 开头的远程绝对路径")

    shared_storage = _cfg_text(cfg, "shared_storage") or "/mnt/jfs"
    shared_storage = posixpath.normpath(shared_storage)
    if not shared_storage.startswith("/") or shared_storage == "/":
        raise ConfigError("shared_storage 必须是以 / 开头的远程目录，且不能是 /")

    partition = _cfg_text(cfg, "partition") or "ai-cluster"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", partition):
        raise ConfigError("partition 只能包含字母、数字、下划线、点和连字符")

    default_image = _cfg_text(cfg, "default_image")
    if default_image:
        if not default_image.startswith("/"):
            default_image = posixpath.join(images_dir, default_image)
        default_image = posixpath.normpath(default_image)

    dataset_dir = _cfg_text(cfg, "dataset_dir")
    if dataset_dir:
        dataset_dir = posixpath.normpath(dataset_dir)
        if not dataset_dir.startswith("/"):
            raise ConfigError("dataset_dir 必须是以 / 开头的远程绝对路径，或留空")

    passphrase_file = _cfg_text(cfg, "passphrase_file")
    if passphrase_file:
        passphrase_file = _expand_local(passphrase_file)

    return {
        "host": host,
        "ssh_port": ssh_port,
        "user": user,
        "ssh_exe": ssh_exe,
        "ssh_key": ssh_key,
        "remote_root": remote_root,
        "images_dir": images_dir,
        "default_image": default_image,
        "default_python": _cfg_text(cfg, "default_python"),
        "partition": partition,
        "dataset_dir": dataset_dir,
        "shared_storage": shared_storage,
        "passphrase_file": passphrase_file,
        "port": local_port,
    }


def apply_config(cfg):
    """把已校验的配置写入模块级变量。"""
    global HOST, SSH_PORT, RUSER, SSH_EXE, KEY, ROOT, IMAGES_DIR
    global DEFAULT_IMAGE, DEFAULT_PY, PARTITION, DATASET_DIR, SHARED_STORAGE
    global PASSPHRASE_FILE, LOCAL_PORT

    env_port = os.environ.get("GPU_CONSOLE_PORT")
    port = cfg["port"]
    if env_port:
        try:
            port = int(env_port)
        except ValueError as exc:
            raise ConfigError("GPU_CONSOLE_PORT 必须是整数") from exc
        if not 1 <= port <= 65535:
            raise ConfigError("GPU_CONSOLE_PORT 必须在 1-65535 之间")

    HOST = cfg["host"]
    SSH_PORT = cfg["ssh_port"]
    RUSER = cfg["user"]
    SSH_EXE = cfg["ssh_exe"]
    KEY = cfg["ssh_key"]
    ROOT = cfg["remote_root"]
    IMAGES_DIR = cfg["images_dir"]
    DEFAULT_IMAGE = cfg["default_image"]
    DEFAULT_PY = cfg["default_python"]
    PARTITION = cfg["partition"]
    DATASET_DIR = cfg["dataset_dir"]
    SHARED_STORAGE = cfg["shared_storage"]
    PASSPHRASE_FILE = cfg["passphrase_file"]
    LOCAL_PORT = port


def check_local_setup():
    """启动前检查本地文件。返回错误消息，没问题返回 None。"""
    if not KEY:
        return "config.json 里没有填写 ssh_key"
    if not os.path.isfile(KEY):
        return "找不到 SSH 私钥：%s\n请检查 config.json 的 ssh_key。" % KEY
    if os.path.isabs(SSH_EXE) or os.sep in SSH_EXE:
        if not os.path.isfile(SSH_EXE):
            return "找不到 ssh 程序：%s\n请检查 config.json 的 ssh_exe。" % SSH_EXE
    elif shutil.which(SSH_EXE) is None:
        return "在 PATH 里找不到 %s。请安装 OpenSSH，或在 config.json 的 ssh_exe 填完整路径。" % SSH_EXE
    if PASSPHRASE_FILE and not os.path.isfile(PASSPHRASE_FILE):
        return "找不到口令文件：%s\n请检查 config.json 的 passphrase_file。" % PASSPHRASE_FILE
    if not os.path.isfile(UI_FILE):
        return "找不到前端文件：%s" % UI_FILE
    return None


def _shutdown_later():
    """等响应发出去之后再关服务。"""
    time.sleep(0.4)
    if _SERVER is not None:
        _SERVER.shutdown()


# --------------------------------------------------------------------------
# ssh 会话：只有配置了 passphrase_file 时才启用 askpass
# --------------------------------------------------------------------------
def _read_passphrase() -> str:
    """从配置指定的口令文件读第一行；没配置就当作私钥无口令。"""
    if not PASSPHRASE_FILE:
        return ""
    try:
        with open(PASSPHRASE_FILE, "r", encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                value = line.rstrip("\r\n")
                if value.strip():
                    return value
    except OSError as exc:
        raise RuntimeError("读不到口令文件：%s" % PASSPHRASE_FILE) from exc
    raise RuntimeError("口令文件是空的：%s" % PASSPHRASE_FILE)


def _write_askpass(phrase: str) -> str:
    """生成不含明文口令的 askpass 小脚本，口令只放在子进程环境变量里。"""
    global ASK_HELPER
    temp_dir = tempfile.gettempdir()
    helper = os.path.join(temp_dir, "gpu_console_askpass.py")
    with open(helper, "w", encoding="ascii", newline="") as fh:
        fh.write(
            "import os, sys\n"
            "sys.stdout.write(os.environ.get('GPU_CONSOLE_SSH_PASSPHRASE', '') + '\\n')\n"
        )
    ASK_HELPER = helper

    if os.name == "nt":
        ask = os.path.join(temp_dir, "gpu_console_askpass.cmd")
        with open(ask, "w", encoding="ascii", newline="") as fh:
            fh.write('@echo off\r\n"%s" "%s"\r\n' % (sys.executable, helper))
    else:
        ask = os.path.join(temp_dir, "gpu_console_askpass.sh")
        with open(ask, "w", encoding="ascii", newline="\n") as fh:
            fh.write("#!/bin/sh\nexec %s %s\n" % (
                shlex.quote(sys.executable), shlex.quote(helper)
            ))
        os.chmod(ask, 0o700)
    return ask


def _make_env() -> dict:
    global ASK_FILE
    env = dict(os.environ)
    env.pop("GPU_CONSOLE_SSH_PASSPHRASE", None)
    phrase = _read_passphrase()
    if phrase:
        ask = _write_askpass(phrase)
        ASK_FILE = ask
        env["GPU_CONSOLE_SSH_PASSPHRASE"] = phrase
        env["SSH_ASKPASS"] = ask
        env["SSH_ASKPASS_REQUIRE"] = "force"
        env["DISPLAY"] = "localhost:0"
    return env


ENV = None
ASK_FILE = None         # 运行时生成的 askpass 脚本，退出时删除
ASK_HELPER = None       # 运行时生成的 askpass Python 小脚本
KNOWN_HOSTS = os.path.join(tempfile.gettempdir(), "gpu_console_known_hosts")


def _ssh_args(remote_cmd: str):
    global ENV
    if ENV is None:
        ENV = _make_env()
    return [
        SSH_EXE, "-T",
        "-p", str(SSH_PORT),
        "-i", KEY,
        "-o", "IdentitiesOnly=yes",
        "-o", "PreferredAuthentications=publickey,password,keyboard-interactive",
        "-o", "NumberOfPasswordPrompts=2",
        "-o", "UserKnownHostsFile=" + KNOWN_HOSTS,
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=15",
        RUSER + "@" + HOST,
        remote_cmd,
    ]


def remote(bash: str, timeout: int = 120):
    """把一段 bash 脚本喂给登录节点的 bash -s，返回 (code, stdout, stderr)。"""
    _ssh_args("bash -s")           # 确保 ENV 已初始化
    proc = subprocess.run(
        _ssh_args("bash -s"),
        input=bash.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        env=ENV,
    )
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", "replace"),
        proc.stderr.decode("utf-8", "replace"),
    )


def remote_stream(remote_cmd: str, reader, length: int, timeout: int = 1800):
    """把 length 个字节从 reader 流式送到远端命令的 stdin（用于上传文件）。"""
    _ssh_args(remote_cmd)
    proc = subprocess.Popen(
        _ssh_args(remote_cmd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=ENV,
    )
    remaining = length
    try:
        while remaining > 0:
            chunk = reader.read(min(262144, remaining))
            if not chunk:
                break
            proc.stdin.write(chunk)
            remaining -= len(chunk)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
    out, err = proc.communicate(timeout=timeout)
    return (
        proc.returncode,
        out.decode("utf-8", "replace"),
        err.decode("utf-8", "replace"),
    )


def in_root(path: str) -> bool:
    """只允许操作个人目录里的东西。远端路径一律按 POSIX 处理。"""
    p = posixpath.normpath(path or "")
    return p == ROOT or p.startswith(ROOT.rstrip("/") + "/")


def q(text) -> str:
    """安全的 shell 单引号引用。"""
    return "'" + str(text).replace("'", "'\\''") + "'"


# --------------------------------------------------------------------------
# 本地作业记录
# --------------------------------------------------------------------------
def load_jobs() -> list:
    if not os.path.exists(JOBS_FILE):
        return []
    try:
        with open(JOBS_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def save_jobs(jobs: list) -> None:
    try:
        with open(JOBS_FILE, "w", encoding="utf-8") as fh:
            json.dump(jobs[-200:], fh, ensure_ascii=False, indent=1)
    except OSError:
        pass


# --------------------------------------------------------------------------
# 各接口的远端脚本
# --------------------------------------------------------------------------
def script_meta() -> str:
    return """
echo "@IMAGES"
ls -1 %s/*.sqsh 2>/dev/null
echo "@PYTHONS"
ls -1d %s/envs/*/bin/python 2>/dev/null
echo "@RECENT"
ls -1dt %s/gpu_runs/*/ %s/*/ 2>/dev/null | head -12
echo "@END"
""" % (q(IMAGES_DIR), q(ROOT), q(ROOT), q(ROOT))


def script_list(path: str) -> str:
    return """
p=%s
if [ ! -d "$p" ]; then echo "NOTDIR"; exit 3; fi
find "$p" -maxdepth 1 -mindepth 1 -printf '%%y\\t%%s\\t%%T@\\t%%f\\n' 2>/dev/null | sort -t"$(printf '\\t')" -k4
""" % q(path)


def script_jobs() -> str:
    return """
echo "@SQUEUE"
squeue -h -u $USER -o '%%i|%%P|%%j|%%t|%%M|%%R|%%b' 2>/dev/null
echo "@END"
"""


def script_log(workdir: str, name: str, jobid: str) -> str:
    out = "%s/logs/%s-%s.out" % (workdir, name, jobid)
    err = "%s/logs/%s-%s.err" % (workdir, name, jobid)
    nohup = "%s/logs/%s.nohup.log" % (workdir, name)
    return """
echo "@STATUS"
squeue -h -j %s -o '%%t|%%M|%%R' 2>/dev/null
echo "@OUT"
if [ -f %s ]; then tail -c 40000 %s; else echo "(还没有输出)"; fi
echo "@NOHUP"
if [ -f %s ]; then tail -c 40000 %s; fi
echo "@ERR"
if [ -s %s ]; then tail -c 12000 %s; fi
echo "@END"
""" % (q(jobid), q(out), q(out), q(nohup), q(nohup), q(err), q(err))


def script_cancel(jobid: str) -> str:
    return """
scancel %s 2>&1 && echo "CANCELLED" || echo "FAILED"
""" % q(jobid)


def script_gpu() -> str:
    """一次 ssh 把 GPU 占用 / 排队 / 总览需要的原料全取回来。"""
    return """
echo "@NODES"
scontrol show node --oneliner 2>/dev/null
echo "@SINFO"
sinfo 2>/dev/null
echo "@RUNNING"
squeue -h -t RUNNING -o '%i|%u|%j|%b|%R|%M|%D' 2>/dev/null
echo "@PENDING"
squeue -h -t PENDING -o '%i|%u|%j|%b|%M|%r|%D' 2>/dev/null
echo "@MINE"
squeue -h -u $USER -o '%i|%P|%j|%t|%b|%M|%R' 2>/dev/null
echo "@END"
"""


def gpu_resources(gres):
    """解析节点 gpu:v100:8(S:0-1) 和作业 gres/gpu:1，保留未指定的型号。"""
    return [(model, int(count)) for model, count in re.findall(
        r"(?:^|,)(?:gres/)?gpu:(?:([A-Za-z0-9_.-]+):)?(\d+)(?=\(|,|$)", gres or ""
    )]


def job_gpu_info(gres, node, state, node_models):
    resources = gpu_resources(gres)
    count = sum(n for _, n in resources)
    models = dict.fromkeys(model for model, _ in resources)
    requested = " / ".join(models) if "" not in models else ""
    model = source = ""
    if count and state in ("R", "CG", "S"):
        if requested:
            model, source = requested, "job"
        elif node in node_models:
            model, source = node_models[node], "node"
    return {"gpus": count, "gpu_model": model, "gpu_model_source": source,
            "gpu_requested_model": requested}


def script_quota() -> str:
    """配额：JuiceFS 把目录配额反映在 df 上。"""
    return """
echo "@HOME"
df -h %s 2>/dev/null | tail -1
echo "@JFS"
df -h %s 2>/dev/null | tail -1
echo "@END"
""" % (q(ROOT), q(SHARED_STORAGE))


USAGE_TTL = 600
_usage_cache = {}
_scan_lock = threading.Lock()


def script_usage(path="", files=False):
    """只在个人目录内扫描，不跟随符号链接。用 NUL 分隔，保留文件名里的空格和换行。"""
    commands = ["set -eo pipefail", "unset CDPATH", "export LC_ALL=C", "cd -P -- " + q(ROOT)]
    if path:
        for part in path.split("/"):
            if part in ("", ".", "..") or "\0" in part:
                raise ValueError("请选择个人目录下的相对路径")
            name = q("./" + part)
            commands.append('if [ -L %s ]; then echo "不能统计符号链接" >&2; exit 1; fi' % name)
            commands.append("cd -P -- " + name)
    if files:
        commands.append(r"find . -xdev -type f -printf '%s\t%P\0' | sort -z -nr | sed -z -n '1,20p'")
    else:
        commands.append("du -x -B1 --null --max-depth=1 .")
    return "\n".join(commands) + "\n"


def scan_usage(path, files):
    code, out, err = remote(script_usage(path, files), timeout=240)
    if code:
        raise RuntimeError(err.strip()[:500] or "统计未完成，请重试")
    rows = []
    total = None
    for record in out.split("\0"):
        if not record:
            continue
        size, name = record.split("\t", 1)
        if not files and name == ".":
            total = int(size)
        else:
            rows.append({"name": name if files else name.removeprefix("./"), "bytes": int(size)})
    if not files and total is None:
        raise RuntimeError("未读取到目录总量")
    rows.sort(key=lambda row: row["bytes"], reverse=True)
    return {"rows": rows, "total": total, "updated": time.time()}


def usage_result(path="", files=False, mode=""):
    """先允许页面取旧快照。串行执行远端扫描，相同目录的并发请求复用结果。"""
    key = (files, path)
    previous = _usage_cache.get(key)
    if mode == "peek":
        return {"snapshot": previous,
                "stale": not previous or time.time() - previous["updated"] >= USAGE_TTL}
    with _scan_lock:
        cached = _usage_cache.get(key)
        if (cached and time.time() - cached["updated"] < USAGE_TTL
                and (mode != "refresh" or cached is not previous)):
            return cached
        result = scan_usage(path, files)
        if key not in _usage_cache and len(_usage_cache) >= 64:
            oldest = min(_usage_cache, key=lambda k: _usage_cache[k]["updated"])
            del _usage_cache[oldest]
        _usage_cache[key] = result
        return result


def script_mkdir(path: str) -> str:
    return "mkdir -p %s && echo OK\n" % q(path)


def script_delete(path: str) -> str:
    return "rm -rf -- %s && echo OK\n" % q(path)


def script_rename(old: str, new: str) -> str:
    return "mv -- %s %s && echo OK\n" % (q(old), q(new))


# --------------------------------------------------------------------------
# HTTP 处理
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "GPUConsole"

    def log_message(self, fmt, *args):  # 安静一点
        pass

    # ---------- 工具 ----------
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    # ---------- GET ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        try:
            if parsed.path in ("/", "/index.html"):
                with open(UI_FILE, "rb") as fh:
                    self._send(200, fh.read(), "text/html; charset=utf-8")
            elif parsed.path == "/api/config":
                self._json(self.api_config())
            elif parsed.path == "/api/meta":
                self._json(self.api_meta())
            elif parsed.path == "/api/list":
                self._json(self.api_list(query.get("path", [ROOT])[0]))
            elif parsed.path == "/api/jobs":
                self._json(self.api_jobs())
            elif parsed.path == "/api/gpu":
                self._json(self.api_gpu())
            elif parsed.path == "/api/quota":
                self._json(self.api_quota())
            elif parsed.path == "/api/usage":
                self._json(usage_result(query.get("path", [""])[0],
                                        query.get("kind", [""])[0] == "files",
                                        query.get("mode", [""])[0]))
            elif parsed.path == "/api/log":
                self._json(self.api_log(query.get("job", [""])[0]))
            else:
                self._json({"error": "not found"}, 404)
        except subprocess.TimeoutExpired:
            self._json({"error": "ssh 超时，检查网络或 VPN"}, 504)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": "%s: %s" % (type(exc).__name__, exc)}, 500)

    # ---------- POST ----------
    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            # 上传的 body 是原始文件字节，不能当 JSON 解析
            if parsed.path == "/api/upload":
                self._json(self.api_upload())
                return
            body = self._read_json()
            if parsed.path == "/api/submit":
                self._json(self.api_submit(body))
            elif parsed.path == "/api/cancel":
                self._json(self.api_cancel(body))
            elif parsed.path == "/api/shutdown":
                self._json(self.api_shutdown())
            elif parsed.path == "/api/mkdir":
                self._json(self.api_mkdir(body))
            elif parsed.path == "/api/delete":
                self._json(self.api_delete(body))
            elif parsed.path == "/api/rename":
                self._json(self.api_rename(body))
            elif parsed.path == "/api/upload":
                self._json(self.api_upload())
            else:
                self._json({"error": "not found"}, 404)
        except subprocess.TimeoutExpired:
            self._json({"error": "ssh 超时，检查网络或 VPN"}, 504)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": "%s: %s" % (type(exc).__name__, exc)}, 500)

    # ---------- 接口实现 ----------
    def api_config(self):
        """给前端的非敏感连接信息；账号、私钥和口令永远不下发。"""
        return {
            "host": HOST,
            "ssh_port": SSH_PORT,
            "root": ROOT,
            "dataset_dir": DATASET_DIR,
            "shared_storage": SHARED_STORAGE,
            "partition": PARTITION,
        }

    def api_meta(self):
        code, out, err = remote(script_meta())
        if code != 0 and not out:
            return {"error": err.strip() or "ssh 失败"}
        section = None
        data = {"images": [], "pythons": [], "recent": [], "root": ROOT,
                "default_image": DEFAULT_IMAGE, "default_py": DEFAULT_PY}
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("@"):
                section = line[1:]
                continue
            if not line:
                continue
            if section == "IMAGES":
                data["images"].append(line)
            elif section == "PYTHONS":
                data["pythons"].append(line)
            elif section == "RECENT":
                data["recent"].append(line.rstrip("/"))
        if not data["images"] and DEFAULT_IMAGE:
            data["images"] = [DEFAULT_IMAGE]
        if not data["pythons"] and DEFAULT_PY:
            data["pythons"] = [DEFAULT_PY]
        return data

    def api_list(self, path):
        path = posixpath.normpath(path or ROOT)
        if not path.startswith("/"):
            path = ROOT
        code, out, err = remote(script_list(path), timeout=60)
        if code != 0 and "NOTDIR" in out:
            return {"error": "不是目录: " + path}
        entries = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) != 4:
                continue
            kind, size, mtime, name = parts
            if name in (".", ".."):
                continue
            try:
                size = int(size)
            except ValueError:
                size = 0
            try:
                mtime = float(mtime)
            except ValueError:
                mtime = 0.0
            entries.append({
                "name": name,
                "dir": kind == "d",
                "size": size,
                "mtime": mtime,
            })
        entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        parent = posixpath.dirname(path.rstrip("/")) or "/"
        return {"path": path, "parent": parent, "entries": entries,
                "root": ROOT}

    def api_jobs(self):
        code, out, err = remote(script_jobs(), timeout=60)
        live = {}
        for line in out.splitlines():
            if line.startswith("@") or not line.strip():
                continue
            parts = line.split("|")
            if len(parts) >= 6:
                live[parts[0]] = {
                    "jobid": parts[0], "partition": parts[1], "name": parts[2],
                    "state": parts[3], "elapsed": parts[4], "node": parts[5],
                    "gres": parts[6] if len(parts) > 6 else "",
                }
        jobs = []
        for rec in reversed(load_jobs()):
            item = dict(rec)
            item["live"] = live.pop(rec["jobid"], None)
            jobs.append(item)
        for extra in live.values():
            jobs.insert(0, {"jobid": extra["jobid"], "name": extra["name"],
                            "script": "", "workdir": "", "live": extra,
                            "external": True})
        return {"jobs": jobs[:60]}

    def api_log(self, jobid):
        if not jobid:
            return {"error": "缺少作业号"}
        rec = None
        for item in load_jobs():
            if item.get("jobid") == jobid:
                rec = item
                break
        if rec is None:
            return {"error": "本地没有这个作业号的记录（不是从这个控制台提交的）"}
        code, out, err = remote(
            script_log(rec["workdir"], rec["name"], jobid), timeout=60
        )
        section, status, stdout, stderr, nohup = None, "", [], [], []
        for line in out.splitlines():
            if line.startswith("@"):
                section = line[1:]
                continue
            if section == "STATUS":
                status = line.strip()
            elif section == "OUT":
                stdout.append(line)
            elif section == "NOHUP":
                nohup.append(line)
            elif section == "ERR":
                stderr.append(line)
        return {"jobid": jobid, "status": status,
                "out": "\n".join(stdout), "err": "\n".join(stderr),
                "nohup": "\n".join(nohup).strip(),
                "record": rec}

    def api_submit(self, body):
        command = (body.get("command") or "").strip()
        if not command:
            return {"error": "请填写运行命令，例如：$HOME/envs/myenv/bin/python -u train.py --epoch 50"}

        script = (body.get("script") or "").strip()
        workdir = (body.get("workdir") or "").strip()
        if not workdir:
            workdir = posixpath.dirname(script) if script.startswith("/") else ROOT
        if not workdir.startswith("/"):
            return {"error": "运行目录必须是绝对路径"}
        if not in_root(workdir):
            return {"error": "运行目录必须位于 %s 之内" % ROOT}

        raw_name = (body.get("name") or "").strip()
        if not raw_name and script:
            raw_name = posixpath.basename(script).rsplit(".", 1)[0]
        name = "".join(ch for ch in (raw_name or "job") if ch.isalnum() or ch in "-_")
        if not name:
            name = "job"

        image = (body.get("image") or DEFAULT_IMAGE).strip()
        if not image:
            return {"error": "没有可用的容器镜像，请检查 images_dir / default_image"}
        try:
            gpus = int(body.get("gpus") or 0)
            minutes = int(body.get("minutes") or 60)
            cpus = int(body.get("cpus") or 4)
        except (TypeError, ValueError):
            return {"error": "GPU 数量 / 时限 / CPU 核数必须是数字"}
        if gpus < 0 or gpus > 8:
            return {"error": "GPU 数量请填 0 到 8（0 = 只用 CPU）"}
        if minutes < 1 or cpus < 1:
            return {"error": "时限和 CPU 核数必须大于 0"}
        nohup = bool(body.get("nohup"))

        runfile = "%s/logs/%s.run.sh" % (workdir, name)
        slurm_path = "%s/logs/%s.slurm" % (workdir, name)
        nohup_log = "%s/logs/%s.nohup.log" % (workdir, name)

        # 用户命令原样写进 run.sh，避免任何引号/管道在多层 shell 里被吃掉
        if nohup:
            body_lines = [
                "nohup bash -c %s > %s 2>&1 &" % (q(command), q(nohup_log)),
                'echo "nohup 已启动, pid $!"',
                "wait $!",
            ]
        else:
            body_lines = [command]

        runsh = "\n".join(
            ["#!/bin/bash", "# 由 GPU 控制台生成", "cd " + workdir, ""] + body_lines + [""]
        )

        sbatch_lines = [
            "#!/bin/bash",
            "#SBATCH --job-name=" + name,
            "#SBATCH --partition=" + PARTITION,
        ]
        if gpus > 0:
            sbatch_lines.append("#SBATCH --gres=gpu:%d" % gpus)
        sbatch_lines += [
            "#SBATCH --ntasks=1",
            "#SBATCH --cpus-per-task=%d" % cpus,
            "#SBATCH --time=%d" % minutes,
            "#SBATCH --output=%s/logs/%s-%%j.out" % (workdir, name),
            "#SBATCH --error=%s/logs/%s-%%j.err" % (workdir, name),
            "",
            "cd " + workdir,
            "",
            "srun --container-image=" + image + " \\",
            "     --container-mounts=" + SHARED_STORAGE + ":" + SHARED_STORAGE + " \\",
            "     --container-workdir=" + workdir + " \\",
            "     --chdir=" + workdir + " \\",
            "     bash " + runfile,
            "",
        ]
        sbatch = "\n".join(sbatch_lines)

        writer = """
set -e
mkdir -p %s
cat > %s <<'GPU_CONSOLE_RUN_EOF'
%s
GPU_CONSOLE_RUN_EOF
chmod +x %s
cat > %s <<'GPU_CONSOLE_SLURM_EOF'
%s
GPU_CONSOLE_SLURM_EOF
chmod +x %s
jid=$(sbatch --parsable %s)
echo "JOBID=${jid%%;*}"
""" % (q(workdir + "/logs"), q(runfile), runsh, q(runfile),
       q(slurm_path), sbatch, q(slurm_path), q(slurm_path))

        code, out, err = remote(writer, timeout=120)
        jobid = ""
        for line in out.splitlines():
            if line.startswith("JOBID="):
                jobid = line.split("=", 1)[1].strip()
        if not jobid:
            return {"error": (err or out or "提交失败").strip()}

        rec = {
            "jobid": jobid, "name": name, "script": script, "workdir": workdir,
            "command": command, "image": image, "gpus": gpus, "minutes": minutes,
            "cpus": cpus, "nohup": nohup, "slurm": slurm_path, "run": runfile,
            "submitted": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with _jobs_lock:
            jobs = load_jobs()
            jobs.append(rec)
            save_jobs(jobs)
        return {"ok": True, "jobid": jobid, "record": rec,
                "out_log": "%s/logs/%s-%s.out" % (workdir, name, jobid)}

    def api_cancel(self, body):
        jobid = str(body.get("job") or "").strip()
        if not jobid:
            return {"error": "缺少作业号"}
        code, out, err = remote(script_cancel(jobid), timeout=60)
        return {"ok": "CANCELLED" in out, "message": (out + err).strip()}

    # ---------- 文件管理 ----------
    def _guard(self, path):
        if not path or not str(path).startswith("/"):
            return "路径必须是绝对路径"
        if not in_root(path):
            return "只允许操作 %s 以内的文件" % ROOT
        return None

    def api_mkdir(self, body):
        parent = str(body.get("path") or "").strip()
        name = str(body.get("name") or "").strip()
        err = self._guard(parent)
        if err:
            return {"error": err}
        if not name or "/" in name or name in (".", ".."):
            return {"error": "文件夹名不合法"}
        target = parent.rstrip("/") + "/" + name
        code, out, err2 = remote(script_mkdir(target), timeout=60)
        if "OK" not in out:
            return {"error": (err2 or out or "创建失败").strip()}
        return {"ok": True, "path": target}

    def api_delete(self, body):
        target = str(body.get("path") or "").strip()
        err = self._guard(target)
        if err:
            return {"error": err}
        if target.rstrip("/") == ROOT.rstrip("/"):
            return {"error": "不能删除个人根目录"}
        code, out, err2 = remote(script_delete(target), timeout=180)
        if "OK" not in out:
            return {"error": (err2 or out or "删除失败").strip()}
        return {"ok": True, "path": target}

    def api_rename(self, body):
        old = str(body.get("path") or "").strip()
        newname = str(body.get("name") or "").strip()
        err = self._guard(old)
        if err:
            return {"error": err}
        if not newname or "/" in newname or newname in (".", ".."):
            return {"error": "新名字不合法"}
        new = old.rsplit("/", 1)[0] + "/" + newname
        code, out, err2 = remote(script_rename(old, new), timeout=60)
        if "OK" not in out:
            return {"error": (err2 or out or "重命名失败").strip()}
        return {"ok": True, "path": new}

    def api_upload(self):
        raw_dir = unquote(self.headers.get("X-Remote-Dir") or "")
        raw_name = unquote(self.headers.get("X-Remote-Name") or "")
        err = self._guard(raw_dir)
        if err:
            return {"error": err}
        if not raw_name or "/" in raw_name or raw_name in (".", ".."):
            return {"error": "文件名不合法"}
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        target = raw_dir.rstrip("/") + "/" + raw_name
        cmd = "mkdir -p %s && cat > %s" % (q(raw_dir), q(target))
        try:
            code, out, err2 = remote_stream(cmd, self.rfile, length)
        except subprocess.TimeoutExpired:
            return {"error": "上传超时"}
        if code != 0:
            return {"error": (err2 or out or "上传失败").strip()}
        return {"ok": True, "path": target, "bytes": length}

    # ---------- 容量 ----------
    def api_quota(self):
        code, out, err = remote(script_quota(), timeout=60)
        data = {"home": None, "jfs": None}
        section = None
        for line in out.splitlines():
            if line.startswith("@"):
                section = line[1:]
                continue
            if not line.strip() or section not in ("HOME", "JFS"):
                continue
            parts = line.split()
            if len(parts) < 5:
                continue
            try:
                pct = int(parts[4].rstrip("%"))
            except ValueError:
                pct = 0
            data["home" if section == "HOME" else "jfs"] = {
                "fs": parts[0], "size": parts[1], "used": parts[2],
                "avail": parts[3], "pct": pct,
                "mount": parts[5] if len(parts) > 5 else "",
            }
        if data["home"] is None and data["jfs"] is None:
            return {"error": (err or out or "读不到配额信息").strip()}
        return data

    def api_shutdown(self):
        """让「关闭GPU控制台.cmd」能一键停掉服务。"""
        threading.Thread(target=_shutdown_later, daemon=True).start()
        return {"ok": True, "message": "服务正在关闭"}

    def api_gpu(self):
        code, out, err = remote(script_gpu(), timeout=90)
        if code != 0 and "@END" not in out:
            return {"error": (err or out or "ssh 失败").strip()}

        section, raw = None, {}
        for line in out.splitlines():
            if line.startswith("@"):
                section = line[1:]
                raw.setdefault(section, [])
                continue
            if section:
                raw.setdefault(section, []).append(line)

        # ---- 节点 ----
        nodes = []
        node_models = {}
        for line in raw.get("NODES", []):
            if "NodeName=" not in line:
                continue
            f = {}
            for tok in line.split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    f[k] = v
            name = f.get("NodeName", "?")
            resources = gpu_resources(f.get("Gres"))
            gpu_total = sum(n for _, n in resources)
            models = dict.fromkeys(model or "未知" for model, _ in resources)
            model = " / ".join(models) or "-"
            # 只有节点全部 GPU 型号一致时，才可补全只申请卡数的作业。
            if len(models) == 1 and "未知" not in models:
                node_models[name] = model
            gpu_used = 0
            for item in f.get("AllocTRES", "").split(","):
                if item.startswith("gres/gpu="):
                    try:
                        gpu_used = int(item.split("=", 1)[1] or 0)
                    except ValueError:
                        gpu_used = 0
            try:
                cpu_total = int(f.get("CPUTot", 0) or 0)
                cpu_used = int(f.get("CPUAlloc", 0) or 0)
            except ValueError:
                cpu_total = cpu_used = 0
            try:
                mem_total = int(f.get("RealMemory", 0) or 0)
                mem_used = int(f.get("AllocMem", 0) or 0)
            except ValueError:
                mem_total = mem_used = 0
            nodes.append({
                "name": name, "state": f.get("State", "?"), "model": model,
                "gpu_total": gpu_total, "gpu_used": gpu_used,
                "gpu_free": max(gpu_total - gpu_used, 0),
                "cpu_total": cpu_total, "cpu_used": cpu_used,
                "cpu_free": max(cpu_total - cpu_used, 0),
                "mem_total_gb": mem_total // 1024,
                "mem_free_gb": max(mem_total - mem_used, 0) // 1024,
            })

        def parse_jobs(lines, fields, default_state=""):
            items = []
            for line in lines:
                if not line.strip():
                    continue
                parts = line.split("|")
                if len(parts) < len(fields):
                    parts += [""] * (len(fields) - len(parts))
                rec = dict(zip(fields, parts))
                rec.update(job_gpu_info(rec["gres"], rec.get("node"),
                                        rec.get("state", default_state), node_models))
                items.append(rec)
            return items

        running = parse_jobs(raw.get("RUNNING", []),
                             ["jobid", "user", "name", "gres", "node", "elapsed", "nodes"], "R")
        pending = parse_jobs(raw.get("PENDING", []),
                             ["jobid", "user", "name", "gres", "waited", "reason", "nodes"], "PD")
        mine = parse_jobs(raw.get("MINE", []),
                          ["jobid", "partition", "name", "state", "gres", "elapsed", "node"])

        sinfo = [l.rstrip() for l in raw.get("SINFO", []) if l.strip()]

        gpu_total = sum(n["gpu_total"] for n in nodes)
        gpu_used = sum(n["gpu_used"] for n in nodes)
        return {
            "nodes": nodes,
            "running": running,
            "pending": pending,
            "mine": mine,
            "sinfo": sinfo,
            "summary": {
                "gpu_total": gpu_total,
                "gpu_used": gpu_used,
                "gpu_free": max(gpu_total - gpu_used, 0),
                "node_count": len(nodes),
                "running_count": len(running),
                "pending_count": len(pending),
                "pending_gpus": sum(j["gpus"] for j in pending),
                "mine_running": sum(1 for j in mine if j["state"] == "R"),
                "mine_pending": sum(1 for j in mine if j["state"] == "PD"),
            },
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        }


# --------------------------------------------------------------------------
def main():
    try:
        apply_config(load_config())
    except ConfigError as exc:
        print("[错误] " + str(exc), file=sys.stderr)
        return 1

    setup_error = check_local_setup()
    if setup_error:
        print("[错误] " + setup_error, file=sys.stderr)
        return 1

    port = LOCAL_PORT
    httpd = None
    for candidate in range(LOCAL_PORT, LOCAL_PORT + 20):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if httpd is None:
        print("[错误] %d-%d 端口都被占用了" % (LOCAL_PORT, LOCAL_PORT + 19))
        return 1

    url = "http://127.0.0.1:%d/" % port
    print("=" * 58)
    print(" GPU 控制台已启动")
    print(" " + url)
    print("")
    print(" 所有集群操作都通过 SSH 在你的个人目录内完成。")
    print(" 关掉这个窗口，或双击「关闭GPU控制台.cmd」即可停止。")
    print("=" * 58)

    global _SERVER
    _SERVER = httpd
    for path, value in ((PORT_FILE, port), (PID_FILE, os.getpid())):
        try:
            with open(path, "w", encoding="ascii") as fh:
                fh.write(str(value))
        except OSError:
            pass

    try:
        if os.environ.get("GPU_CONSOLE_NO_BROWSER") != "1":
            webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        for path in (PORT_FILE, PID_FILE, ASK_FILE, ASK_HELPER, KNOWN_HOSTS):
            if not path:
                continue
            try:
                os.remove(path)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
