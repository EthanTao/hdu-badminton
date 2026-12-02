"""时钟工具：SNTP 对时 + 毫秒级定时。

抢场地是毫秒级竞争，本地系统时钟可能有几十到几百毫秒偏差。
启动时先向 NTP 服务器问一次时间，得到「服务器时间 - 本地时间」的偏移，
之后所有定时都按服务器时间换算成本地时间去等。
"""
from __future__ import annotations

import socket
import statistics
import struct
import time

NTP_EPOCH_OFFSET = 2_208_988_800  # 1900-01-01 到 1970-01-01 的秒数
DEFAULT_NTP = "ntp.aliyun.com"


def _query(server: str, port: int = 123, timeout: float = 1.5) -> float:
    """发一个 SNTP 请求，返回 (服务器时间 - 本地时间) 的估计值（秒）。"""
    packet = b"\x1b" + 47 * b"\x00"  # LI=0, VN=3, Mode=3 (client)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        t0 = time.time()
        sock.sendto(packet, (server, port))
        data, _ = sock.recvfrom(1024)
        t3 = time.time()
    if len(data) < 48:
        raise ValueError("SNTP 回包过短")
    seconds, fraction = struct.unpack("!II", data[40:48])
    server_time = seconds - NTP_EPOCH_OFFSET + fraction / 2**32
    # 用「发送前/收到后」的中点近似本地时间
    return server_time - (t0 + t3) / 2


def time_offset(server: str = DEFAULT_NTP, samples: int = 3) -> float:
    """多次采样取中位数。失败返回 0.0（不校准）。"""
    estimates: list[float] = []
    for _ in range(samples):
        try:
            estimates.append(_query(server))
        except OSError as exc:  # 断网、DNS 失败、UDP 123 被封
            print(f"[clock] NTP 查询失败: {exc}")
    if not estimates:
        print("[clock] 对时失败，使用本地时钟（可能偏差上百毫秒）")
        return 0.0
    offset = statistics.median(estimates)
    print(f"[clock] NTP 偏移 {offset * 1000:+.0f} ms（服务器 - 本地）")
    return offset


def sleep_until(local_epoch: float, spin_s: float = 0.015) -> None:
    """睡到本地时间 local_epoch，最后 spin_s 秒忙等，避免 sleep 抖动。"""
    while True:
        remain = local_epoch - time.time()
        if remain <= 0:
            return
        if remain > spin_s:
            time.sleep(min(remain - spin_s, 0.2))
        else:
            while time.time() < local_epoch:
                pass
