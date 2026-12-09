#!/usr/bin/env python3
"""pi agent 的 RPC 客户端（Python 实现）

通过长驻的 `pi --mode rpc` 子进程与 agent 交互，保持同一会话上下文
（跨句记忆）。用法:

    from pi_rpc import PiRpcClient
    c = PiRpcClient(session_id="voice", cwd=os.path.expanduser("~"))
    print(c.prompt("你好"))
    c.close()
"""
import json
import os
import subprocess
import threading
import time

PI_BIN = os.path.expanduser("~/.pi/agent/bin/pi")


class PiRpcClient:
    def __init__(self, session_id="voice", cwd=None, model=None,
                 timeout=600, logfile=None):
        """启动 pi RPC 子进程。

        session_id: 会话 ID，None 表示 --no-session（无记忆）
        cwd:        agent 的工作目录（默认 $HOME）
        model:      可选，如 "deepseek-v4-pro"
        timeout:    单次 prompt 的超时秒数
        """
        cwd = cwd or os.path.expanduser("~")
        cmd = [PI_BIN, "--mode", "rpc"]
        if session_id:
            cmd += ["--session-id", session_id]
        else:
            cmd += ["--no-session"]
        if model:
            cmd += ["--model", model]

        stderr = open(logfile, "ab") if logfile else subprocess.DEVNULL
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            cwd=cwd,
        )
        self.timeout = timeout
        self._seq = 0
        self._lock = threading.Lock()
        # 等子进程起来，若有启动错误也能早点暴露
        time.sleep(0.2)
        if self.proc.poll() is not None:
            raise RuntimeError(f"pi 进程启动失败，退出码 {self.proc.returncode}")

    def _next_id(self):
        self._seq += 1
        return f"req-{self._seq}"

    def _send(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n"
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def _readline(self):
        if self.proc.stdout is None:
            raise RuntimeError("pi stdout 不可用")
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("pi 进程意外退出（stdout EOF）")
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return {"type": "_unparsed"}

    def prompt(self, message):
        """发送一条用户消息，等待 agent 处理完毕，返回最终回复文本。"""
        with self._lock:
            rid = self._next_id()
            self._send({"id": rid, "type": "prompt", "message": message})

            deadline = time.time() + self.timeout
            while True:
                if time.time() > deadline:
                    raise TimeoutError(f"pi 响应超时（>{self.timeout}s）")
                r = self._readline()
                t = r.get("type")
                if (t == "response" and r.get("id") == rid
                        and r.get("command") == "prompt"):
                    if not r.get("success"):
                        raise RuntimeError(f"prompt 被拒绝: {r.get('error')}")
                    disp = (r.get("data") or {}).get("disposition", "")
                    if disp == "handled":
                        # 被扩展/输入处理器消费，没有新的 run，直接取文本
                        break
                elif t == "agent_settled":
                    break

            # 取最终回复文本
            rid2 = self._next_id()
            self._send({"id": rid2, "type": "get_last_assistant_text"})
            while True:
                if time.time() > deadline:
                    raise TimeoutError("获取最终文本超时")
                r = self._readline()
                if (r.get("type") == "response"
                        and r.get("id") == rid2
                        and r.get("command") == "get_last_assistant_text"):
                    return (r.get("data") or {}).get("text") or ""

    def close(self):
        """优雅关闭：关闭 stdin 请求有序退出。"""
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=15)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=5)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


if __name__ == "__main__":
    import sys
    client = PiRpcClient(session_id="voice")
    try:
        msg = sys.argv[1] if len(sys.argv) > 1 else "请只回复两个字：收到"
        print(client.prompt(msg))
    finally:
        client.close()
