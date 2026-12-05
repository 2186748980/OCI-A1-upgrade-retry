<div align="center">

# OCI A1 Upgrade Retry

### 甲骨文免费 A1 实例：没有就建 4 核 24G，有 2 核 12G 就升到 4 核 24G

**循环调用甲骨文官方 API，直到机房有容量为止。**

*Loop the official OCI API until the host has capacity — create a new 4 OCPU / 24 GB instance if you have none, or upgrade your 2 OCPU / 12 GB one to 4 OCPU / 24 GB.*

[![Oracle](https://img.shields.io/badge/Oracle-A1%20Free-C74634)](https://www.oracle.com/cloud/free/)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab)](https://www.python.org/)
[![Retry](https://img.shields.io/badge/重试-每120秒-2ea44f)](./upgrade_retry.py)
[![License](https://img.shields.io/github/license/2186748980/OCI-A1-upgrade-retry)](./LICENSE)

<br>

**第一次使用？** → [先用起来](#先用起来)  
**想直接让 Muse 帮你弄？** → [Muse 指令](./MUSE_INSTRUCTIONS.md)  
**两种情况怎么分？** → [两种情况](#两种情况)

</div>

---

## ⚡ 先用起来

```bash
git clone https://github.com/2186748980/OCI-A1-upgrade-retry.git
cd OCI-A1-upgrade-retry
python3 -m venv venv
./venv/bin/pip install oci
```

再做两件事就能跑：

1. **API 密钥**：控制台右上角头像 → **My profile** → **API Keys** → **Add API key** → **Generate API key pair**，下载 `.pem` 私钥，放到 `~/.oci/`（`chmod 600`），把控制台给的配置贴进 `~/.oci/config`。
2. **告诉脚本盯哪台机子**（二选一，不填就按名字找，找不到就新建）：

```bash
export OCI_INSTANCE_ID=ocid1.instance.oc1..xxxx   # 升配这一台
# 或者
export OCI_INSTANCE_NAME=arm-server               # 按名字找 / 新建时用这个名字
```

新建机子还要一个 SSH 公钥（没有它脚本拒绝建机子）：

```bash
ssh-keygen -t ed25519 -f ~/.oci/ssh-key   # 还没有密钥对的话
export OCI_SSH_PUBLIC_KEY_FILE=~/.oci/ssh-key.pub
```

然后：

```bash
./venv/bin/python upgrade_retry.py   # 前台跑，日志同时写 upgrade_retry.log
# 或者不用 systemd 的后台跑法：
./run.sh
```

> 密钥刚生成要几分钟才生效，写操作一开始可能报 401 `NotAuthenticated`，等几分钟再试一次，别反复刷。

---

## 🌟 这是什么？

甲骨文 Always Free 的 A1 实例（`VM.Standard.A1.Flex`）想拿到 4 核 24G，难的不是操作，是**机房没容量**。控制台点一下报 `Out of host capacity`，只能等——这个脚本替你等。

**OCI A1 Upgrade Retry 不是抢机工具，也不是甲骨文官方项目。**

它就是一个重试循环：每 120 秒调一次官方 API，有容量就升上去，没容量就把机子恢复原样再等下一轮。

```text
        有 2 核 12G 的机子 ──────┐
                                │
        没有机子 ───────────────┼──→ 先查有没有机子
                                │         │
                                │         ▼
                                │    找到了 → 升配
                                │    没找到 → 新建 4 核 24G
                                │         │
                                │         ▼
                                │    有容量？── 否 → 恢复原样，等 120 秒再试
                                │         │
                                │         ▼
                                │    是 → 4 核 24G，RUNNING
```

> **核心目标只有一个：一次失败不把机子晾在停机状态。**

*The hard part of getting 4 OCPU / 24 GB on an Always Free A1 instance isn't the operation — it's host capacity. This script loops the official API every 120 seconds until capacity appears, and a failed attempt never leaves your instance stopped.*

---

## 📦 两种情况

| 情况 | 脚本怎么做 | 结果 |
| --- | --- | --- |
| 没有机子 | `LaunchInstance` 直接建一台 4 核 24G | 新机子，RUNNING，日志里有新 OCID 和公网 IP |
| 有 2 核 12G 的机子 | `UpdateInstance` 升到 4 核 24G | 同一台机子，IP 和启动盘不变 |
| 已经是 4 核 24G 且在跑 | 什么都不做 | 直接报成功，退出 |

怎么分，先查再定：

```text
OCI_INSTANCE_ID 填了？
      │
      ├─ 填了 → GetInstance 查这台
      │         ├─ 找到了 → 升配
      │         ├─ 404 → 新建
      │         └─ 已经 4 核 24G 在跑 → 成功
      │
      └─ 没填 → 按名字 OCI_INSTANCE_NAME（默认 arm-server）找
                ├─ 找到一台 → 升配
                ├─ 没找到 → 新建
                └─ 找到多台 → 停下来，让你填 OCI_INSTANCE_ID 指定
```

---

## 🧠 怎么工作？

### 升配（Upgrade）

1. `GetInstance`：已经是目标形状且 RUNNING → 成功，退出。
2. 机子在跑 → 先停机（改 Flex 形状必须停机，和控制台一样），等 STOPPED。
3. `UpdateInstance` 改成目标形状（默认 4 核 24G）。
4. 成功 → 开机，等 RUNNING，核对形状。
5. `Out of host capacity` → **先把机子开回来**，等 RUNNING，睡 120 秒再试。每轮服务大概断一分钟。
6. 其他 API 错误（401 / 403 / 404 / 429、权限、参数）→ **立刻停，退出码 3**。盲目重试鉴权或限流错误有锁号风险——这点和 `oci_retry.py` 不一样，它是所有 `ServiceError` 都重试。

### 新建（Create）

1. **先查 SSH 公钥**，没有就退出码 2，什么都不建。脚本绝不建没有 SSH 钥匙的机子，也不会悄悄帮你生成密钥。
2. 有 `arm-vcn` / `arm-subnet` 就复用，没有就新建（网关、`0.0.0.0/0` 路由、放行 22/80/443）。取第一个可用区和最新的 Canonical Ubuntu 镜像。
3. `LaunchInstance` 建目标形状（默认 4 核 24G，启动盘 100G）。没容量就睡 120 秒再试；其他错误同样立刻停，退出码 3。
4. 建成功 → 等 RUNNING，核对形状，日志里记下新 OCID 和公网 IP。**新建绝不删改任何已有实例。** 如果脚本在建机子被接受后被杀掉，重跑会按名字找到这台新机子继续走，而不是再建一台。

---

## 🔧 配置

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `OCI_INSTANCE_ID` | —（可选） | 要升配的实例 OCID。不填就按名字找 |
| `OCI_INSTANCE_NAME` | `arm-server` | 要找的名字 / 新建时用的名字 |
| `OCI_REGION` | `~/.oci/config` 里的 region | 区域，例如 `ap-singapore-1` |
| `OCI_TARGET_OCPUS` | `4` | 目标 CPU 核数 |
| `OCI_TARGET_MEMORY_GBS` | `24` | 目标内存（GB） |
| `OCI_RETRY_INTERVAL` | `120` | 两次尝试间隔（秒） |
| `OCI_CONFIG_FILE` | `~/.oci/config` | OCI 配置文件路径 |
| `OCI_BOOT_VOLUME_SIZE_IN_GBS` | `100` | 新建机子的启动盘（GB，免费总额 200G） |
| `OCI_UBUNTU_VERSION` | `24.04` | 新建机子的 Ubuntu 版本 |
| `OCI_SSH_PUBLIC_KEY_FILE` | `~/.oci/ssh-key.pub` | 新建机子用的 SSH 公钥文件 |
| `OCI_SSH_PUBLIC_KEY` | — | SSH 公钥原文（优先于文件） |

`~/.oci/config` 示例：

```ini
[DEFAULT]
user=ocid1.user.oc1..xxxx
fingerprint=xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx
tenancy=ocid1.tenancy.oc1..xxxx
region=ap-singapore-1
key_file=~/.oci/oci_api_key.pem
```

---

## 🔄 长期挂着跑

升配要等多久没人知道，原帖作者试了 **1448 次、约 3 天**才成功。挂 systemd + 看门狗最省心：

```bash
# 1. 改好 oci-upgrade-retry.service 里的占位路径（/home/YOUR_USER/...），拷进去：
sudo cp oci-upgrade-retry.service oci-upgrade-retry-watchdog.service \
        oci-upgrade-retry-watchdog.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable oci-upgrade-retry.service oci-upgrade-retry-watchdog.timer

# 2. 启动
sudo systemctl start oci-upgrade-retry.service
sudo systemctl start oci-upgrade-retry-watchdog.timer

# 3. 看日志
sudo systemctl status oci-upgrade-retry.service
tail -f upgrade_retry.log
```

看门狗每 20 分钟巡检一次，服务死了就拉起来。

> `RestartPreventExitStatus=2 3`：缺配置（退出 2）或致命 API 错误（退出 3）不会被重启，只有崩溃才会。看门狗看到日志里有 `FATAL` 也不重启，坏密钥不会一直刷甲骨文。
>
> 中途停服务可能把机子留在 STOPPED 状态，看门狗（或下次运行）会先查状态再开回来。停之前先看一眼日志。

`usage_check.py` 是个只读小工具：列实例形状、拉每天的 Usage API 费用（按服务分组），用来核对升配到底是不是 $0。跑之前改一下文件顶部的日期范围。

---

## 📁 项目结构

```text
OCI-A1-upgrade-retry/
│
├── upgrade_retry.py               # ⭐ 主循环：先查有没有机子，再升配或新建
├── MUSE_INSTRUCTIONS.md           # 复制发给 Muse 的指令（中文 + English）
├── usage_check.py                 # 只读小工具：实例形状 + 每天费用
├── oci-upgrade-retry.service      # systemd 服务
├── oci-upgrade-retry-watchdog.service
├── oci-upgrade-retry-watchdog.timer  # 看门狗，每 20 分钟
├── watchdog.sh                    # 看门狗逻辑
├── run.sh                         # 不用 systemd 的后台跑法
├── LICENSE                        # MIT
└── README.md                      # 项目主页
```

---

## ❓ 常见问题

### 密钥刚生成就报 401，是不是密钥错了？

不一定。新密钥写操作（STOP / START / UpdateInstance / LaunchInstance）要几分钟才生效，读操作先通。等几分钟重启一次就行，别反复刷。

### 升到 4 核 24G 就一定免费吗？

**不一定。** 2026-06-15 之后甲骨文把免费 A1 额度从 4 核 24G 降到了 **2 核 12G**（见 WendyChen330/oci-arm-retry 的 README）。PAYG 账号升上去还免不免费，看实际账单——用 `usage_check.py` 拉每天的费用，Compute、块存储、网络全是 $0.0000 才算数。

### 升配中途停了服务，机子会不会一直停着？

有可能留在 STOPPED。看门狗或下次运行会先查状态再开回来，停之前先看日志。

### 新建时脚本被杀掉了，会不会重复建两台？

不会。重跑会按名字找到已建好的那台，继续走完，不会再建一台。

### 这是甲骨文官方项目吗？

**不是。** 个人项目，只调官方 `oci` SDK。

---

## 🔗 来源

- [linux.do 帖子 3236909](https://linux.do/t/topic/3236909)：《让 Muse 抢甲骨文大阪：从 0 到 2核12G，再升级到 4核24G》——本项目的方法来源
- [WendyChen330/oci-arm-retry](https://github.com/WendyChen330/oci-arm-retry)：原帖作者的抢机脚本（只有 `LaunchInstance` 抢新机部分，没有升配脚本）

---

## ⚠️ 使用提醒

成功之后必须做的事：

1. 核对实例是目标形状且 RUNNING。升配：IP 和启动盘和原来一样；新建：日志里的新公网 IP 就是 SSH 地址。
2. **去控制台把这把 API 密钥删掉**（My profile → API Keys → 删除）。它只在重试循环里需要。
3. **核对账单是 $0**（见上面常见问题）。没核到 $0 之前，别当它免费。
4. 停掉服务和定时器：`sudo systemctl stop/disable oci-upgrade-retry oci-upgrade-retry-watchdog.timer`。

其他：

- 仓库里没有任何凭证，脚本只读 `~/.oci/config` 和 `.pem` 密钥文件。
- 永远别提交 `.pem` / `.key`、 `~/.oci/config`、`proxy.env`、`*.log`——见 `.gitignore`。
- 每轮升配尝试机子会停约 1 分钟，别拿它跑不能断的服务。

---

## ❤️ 致谢

感谢：

- [WendyChen330](https://github.com/WendyChen330) 及其 `oci-arm-retry` 项目
- [linux.do 帖子 3236909](https://linux.do/t/topic/3236909) 的作者
- 所有提问题、反馈和帮助测试的人

没有原帖的方法，就不会有这个脚本。

---

<div align="center">

### 如果这个项目帮到了你，欢迎给仓库点一个 ⭐ Star

**等的就是容量，这脚本替你等。**

</div>
