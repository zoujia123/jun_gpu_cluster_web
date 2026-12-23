# GPU 控制台（本地网页版）

一个只在本机运行的网页，用来 **浏览集群文件 / 上传文件 / 提交 Slurm 作业 / 查看 GPU 状态 / 查看存储配额**。

> 这个仓库里不包含任何人的集群账号、私钥或口令。  
> 每个人复制一份 `config.example.json` 为 `config.json`，填上 **自己的** SSH 登录信息即可。

页面启动后监听 `http://127.0.0.1:8765/`。只绑定本机回环地址，不会对局域网或公网开放。

---

## 能做什么

- **提交作业**：浏览集群上的个人目录，选脚本、填命令、选容器镜像、GPU 数量、时限、CPU 核数，生成 sbatch 并提交。
- **文件管理**：上传文件 / 整个文件夹，新建文件夹，改名、删除。所有写操作都被限制在 `remote_root` 内。
- **GPU 状态**：节点 GPU / CPU / 内存使用情况、运行中任务、排队任务、自己的任务。
- **容量**：个人目录配额、共享存储用量，以及逐目录统计。
- **日志**：查看从这个控制台提交的作业输出和错误日志。

只使用 Python 标准库，**不需要 `pip install`**。

---

## 环境要求

- Windows 10/11（仓库自带双击启动 / 关闭脚本；macOS / Linux 也可直接运行 `python3 server.py`）
- Python 3.9+
- Git（可选，下载压缩包也可以）
- OpenSSH 客户端：`ssh` 在 PATH 里，或在 `config.json` 的 `ssh_exe` 里填完整路径
- 能访问集群登录节点（校内网 / VPN）
- 你自己的集群账号，以及一把能登录集群的 SSH 私钥

---

## 第一步：准备自己的 SSH 登录

如果你已经有能登录集群的私钥，直接用即可，不需要重新生成。

如果要新建一把：

```cmd
ssh-keygen -t ed25519 -f "%USERPROFILE%\.ssh\gpu_console_ed25519" -C "your-name"
```

- 需要把生成的 `gpu_console_ed25519.pub` 交给集群管理员，或追加到集群账号的 `~/.ssh/authorized_keys`。
- 如果实验室使用 SSH 证书，把配套的 `gpu_console_ed25519-cert.pub` 放在私钥同一目录；用 `-i` 指定私钥时 OpenSSH 会自动尝试这个证书。
- 如果生成时设置了口令，请参考下面的“口令文件”设置；如果没设置口令，`passphrase_file` 留空即可。

先在本机验证能登录：

```cmd
ssh -p <ssh_port> -i "%USERPROFILE%\.ssh\gpu_console_ed25519" <user>@<host>
```

把 `<ssh_port>`、`<user>`、`<host>` 换成 `config.json` 里的值。这一步能成功，网页才有可能连上集群。

### 口令文件

- **私钥没有口令**：`config.json` 里 `passphrase_file` 留空。
- **私钥有口令**：新建一个文本文件，例如：

```cmd
notepad "%USERPROFILE%\.ssh\gpu_console_passphrase.txt"
```

第一行写私钥口令，保存后把路径填到 `passphrase_file`：

```json
"passphrase_file": "~/.ssh/gpu_console_passphrase.txt"
```

口令文件是本地明文文件，务必放在仓库之外，不要提交到 Git。网页只在启动本地 `ssh` 子进程时读取它，不会把口令内容发送到浏览器或写入网页。

> 本项目不使用 `ssh-agent`，请按“无口令私钥”或“`passphrase_file`”二选一配置。

---

## 第二步：填写 `config.json`

在项目目录里执行：

```cmd
copy config.example.json config.json
notepad config.json
```

`config.example.json` 是模板，**不要把 `user`、`remote_root` 等占位值原样提交**。`config.json` 已被 `.gitignore` 排除，只留在你自己电脑上。

### 配置项说明

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `host` | 是 | 集群登录节点地址 |
| `ssh_port` | 否 | SSH 端口，默认 `22`；示例里是 `9822` |
| `user` | 是 | **你自己的**集群用户名 |
| `ssh_key` | 是 | 本地私钥路径，支持 `~` 和 `%USERPROFILE%` 环境变量。例如 `~/.ssh/gpu_console_ed25519` |
| `passphrase_file` | 否 | 私钥口令文件；无口令就留空。只读取第一行 |
| `ssh_exe` | 否 | 默认 `ssh`。如果 PATH 里找不到，填 Windows OpenSSH 的完整路径 |
| `remote_root` | 是 | 集群上的个人目录，例如 `/mnt/jfs/users/<你的用户名>`。所有上传、新建、改名、删除都限制在这里 |
| `images_dir` | 否 | 容器镜像 `.sqsh` 所在目录 |
| `default_image` | 否 | 默认容器镜像；可填文件名（相对 `images_dir`）或绝对路径 |
| `default_python` | 否 | 默认 Python 解释器，例如 `$HOME/envs/<环境名>/bin/python`；留空则使用远端自动发现的环境 |
| `partition` | 否 | Slurm 分区名，默认 `ai-cluster` |
| `dataset_dir` | 否 | 可选的数据集快捷入口；留空则不显示“数据集”按钮 |
| `shared_storage` | 否 | 容器挂载和共享存储显示的路径，默认 `/mnt/jfs` |
| `port` | 否 | 本机网页端口，默认 `8765` |

示例文件中的 `host`、`ssh_port`、`images_dir`、`partition`、`shared_storage`、`dataset_dir` 是当前实验室集群的示例值；如果你们集群不同，请按管理员提供的信息修改。**`user` 和 `remote_root` 一定要改成你自己的**。

> `remote_root` 请填你自己的个人目录，不要填 `/mnt/jfs` 这种共享根目录。网页允许删除该目录内的文件。

### 可选：使用别的配置文件

默认读取项目目录下的 `config.json`。临时指定其他文件可以设置环境变量：

```cmd
set GPU_CONSOLE_CONFIG=D:\my-configs\gpu_console.json
python server.py
```

### 配置检查

启动时会检查：

- `config.json` 是否存在、JSON 是否合法、必填项是否齐全
- 私钥和（如果填写了）口令文件是否存在
- `ssh` 程序是否存在
- 前端文件是否存在

检查不通过时，黑色窗口会打印明确错误，不会带着错误配置运行。

---

## 第三步：启动与关闭

| 双击 | 作用 |
| --- | --- |
| **启动GPU控制台.cmd** | 启动服务并自动打开浏览器。黑色窗口就是服务本体，不要关 |
| **关闭GPU控制台.cmd** | 先请求服务优雅退出，再清理残留进程和临时文件 |

也可以手动：

```cmd
python server.py
```

- 浏览器打开 `http://127.0.0.1:8765/`
- 如果 8765 被占用，会依次尝试 8766–8784
- 想固定端口，可在 `config.json` 改 `port`，或启动前设置 `GPU_CONSOLE_PORT`
- 不勾选自动开浏览器可设置 `GPU_CONSOLE_NO_BROWSER=1`
- 关掉黑色窗口或 `Ctrl+C` 即可停止服务

服务停止时会清理 `server.port`、`server.pid`、临时 askpass 文件和临时 known_hosts。

---

## 使用说明

### 1. 提交作业

左侧是集群文件树，右侧是运行配置。

- **单击文件** → 填入“脚本”，并在左侧文件所在目录生成运行命令。
- **单击文件夹** → 进入该目录。
- 鼠标移到文件行上 → 出现“改名 / 删除”。
- 顶部按钮支持 **新建文件夹 / 上传文件 / 上传文件夹**，也可以直接拖入文件或整个文件夹。
- 文件树默认从 `remote_root` 开始；目录外的位置可以浏览，但上传 / 新建 / 改名 / 删除会被后端拒绝。
- 如果配置了 `dataset_dir`，会显示一个便捷入口；该位置通常只读。
- 上传路径为：浏览器 → 本机 Python → SSH → 集群。大文件慢是正常的。
- 嵌套文件夹上传时会自动在远端建好目录。

运行配置：

| 字段 | 说明 |
| --- | --- |
| 运行命令 | 自由填写。会原样写入 `logs/<作业名>.run.sh`，再由 srun 在容器里执行 |
| Python 解释器 | 仅用于把解释器路径填进命令，不直接决定运行什么 |
| 容器镜像 | 提供 CUDA / cuDNN / 系统库的 `.sqsh` 镜像 |
| GPU 数量 | `0` 到 `8`；`0` 表示纯 CPU，不生成 `--gres` |
| 时限（分钟） | Slurm `--time` |
| CPU 核数 | `--cpus-per-task` |
| 作业名 | squeue 里的名字，留空取脚本名 |
| nohup | 通常不需要，见下文 |

Slurm 作业本身就运行在计算节点上，关掉终端不会影响它。勾选 nohup 会额外包一层 `nohup ... &`，并把输出另写到 `logs/<作业名>.nohup.log`，通常不用勾。

提交后会在运行目录的 `logs/` 下生成：

```text
logs/<作业名>.run.sh    ← 你写的命令
logs/<作业名>.slurm     ← sbatch 脚本
```

日志在 `logs/<作业名>-<作业号>.out` 和 `.err`。

### 2. GPU 状态

三个子页每 10 秒刷新：

- **总览**：空闲 GPU、运行中任务、排队任务、自己的任务、节点数、`sinfo`
- **占用**：各节点 GPU / CPU / 内存用量，以及正在占卡的任务
- **排队**：排队任务及原因、自己的任务

作业表单独显示 GPU 数量与型号。运行中的作业优先使用 Slurm 作业记录里的 GPU 类型。若作业只指定卡数，且所在节点只有一种型号，页面会用该型号补全并加虚线下划线，悬停可查看来源。无法确认时显示“未知”。排队中只显示申请的型号或“待分配”。

这是 Slurm 的分配层面数据。如果想知道卡上实际在跑什么，可以登录节点执行：

```bash
srun --jobid=<作业号> --overlap nvidia-smi
```

### 3. 容量

- 个人目录已用 / 配额
- 剩余可用
- 共享存储用量
- 所有一级目录的占用、占比和空间分布图
- 按需展开子目录、扫描个人目录下最大的 20 个文件

打开「容量」会自动统计个人目录。点击文件夹展开下一级，可以搜索已展开的目录、按名称或大小排序、隐藏以点开头的目录。环形图显示个人目录中占用最大的五个目录，其余部分合并显示。每行的占比以所在上级目录为分母，筛选不改变占比。

- **刷新**。本机服务在内存中保存最近的统计结果。10 分钟内再次进入会直接复用，过期后先显示已有结果，再更新。服务重启后缓存清空。点击「重新统计」刷新一级目录，展开行右侧的 ↻ 单独更新该目录。失败时保留上一次成功结果和时间。
- **大文件排行**。点击「扫描大文件」才会递归扫描个人目录，按文件的逻辑大小列出前 20 个普通文件。再次点击可更新。
- **配额提醒**。配额使用率达到 80% 时显示黄色提醒，达到 90% 时显示红色提醒。

配额来自 `df -h`，目录实际占用来自 `du`。本层文件和目录自身的开销单独汇总。统计时间、块分配、硬链接及配额计量方式可能造成差异。统计使用集群上的 GNU `du`、`find`、`sort`、`sed`，不跟随符号链接，不跨文件系统递归扫描。

### 4. 容器镜像与 Python 解释器

这是两层不同的东西：

```text
容器镜像（.sqsh）：Ubuntu + CUDA + cuDNN + 基础 Python，提供底座
Python 解释器（venv）：你自己的包，必须运行在某个镜像底座上
```

所以运行环境 = 容器镜像 + 解释器，两个都要选。镜像里自带的 PyTorch 通常不是你要用的版本；你的 venv 才是。

---

## 安全边界

- 网页只监听 `127.0.0.1`，**不要**把它通过端口转发或反向代理暴露到公网；它是单人本地工具，不是多用户网站。
- 网页不接收、不保存你的密码；账号、私钥路径和口令文件都只在本机使用。
- `config.json` 中的 `user`、`ssh_key`、`remote_root` 是个人配置，**不进 Git**。
- 所有远端文件写操作（上传、新建、改名、删除）都只允许在 `remote_root` 以内，后端会校验。
- 删除操作不可恢复；共享目录、数据集目录只能在 `config.json` 中作为浏览入口，不要设为 `remote_root`。
- 提交的作业会写入 Slurm 分区并在容器中执行你填写的命令，请确认命令内容。

---

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 黑色窗口一闪而过 | 在 cmd 里 `cd` 到项目目录，执行 `python server.py` 看完整报错 |
| `找不到配置文件` | 复制 `config.example.json` 为 `config.json` 并填写；确认文件名不是 `config.json.txt` |
| `找不到 SSH 私钥` | 检查 `ssh_key` 路径；确认 `~` 指向当前用户目录 |
| `找不到 ssh 程序` | 安装 OpenSSH，或把 `ssh.exe` 完整路径填到 `ssh_exe` |
| `Permission denied (publickey)` | 公钥是否已加入集群账号；证书是否放对位置；先用 `ssh -i ...` 单独测试 |
| `UNPROTECTED PRIVATE KEY FILE` | Windows 私钥权限过宽。文件属性 → 安全 → 高级 → 禁用继承，只保留当前用户的读取权限后重试 |
| 页面能开但一直转圈 / `ssh 超时` | 检查 VPN / 网络，以及 `host`、`ssh_port`、`user` 是否正确 |
| 端口被占用 | 服务会自动尝试下一个端口；也可以在 `config.json` 改 `port` |
| 关闭时说 failed to stop | 按提示执行 `taskkill /PID <号> /F`，或在任务管理器结束 `python.exe` |
| 上传大文件很慢 | 流量经过“浏览器 → 本机 → SSH → 集群”，慢是正常的 |
| 拖文件夹没反应 | 部分浏览器不支持拖拽目录，改用“上传文件夹”按钮 |
| 日志显示还没有输出 | 作业可能仍在排队；如果勾了 nohup，查看 `.nohup.log` |
| 改了配置但没生效 | 关掉黑色窗口，重新启动服务 |

---

## 为什么 `.cmd` 里没有中文

`cmd.exe` 解析批处理文件时对多字节字符有 bug，即使加 UTF-8 BOM 也可能把中文拆成奇怪命令。所以：

- `启动GPU控制台.cmd`、`关闭GPU控制台.cmd`、`_stop_console.ps1` 保持 **纯 ASCII**
- 中文界面文字在 `ui.html`、`server.py` 和 `_help_stop.txt` 中

修改这些脚本时请保持纯 ASCII。

---

## 文件说明

| 文件 | 说明 |
| --- | --- |
| `启动GPU控制台.cmd` / `关闭GPU控制台.cmd` | Windows 双击启动 / 关闭 |
| `server.py` | 后端：本地 HTTP 服务、SSH 调用、读取 `config.json` |
| `ui.html` | 前端页面，三个标签页 |
| `config.example.json` | 配置模板（可提交） |
| `config.json` | 每个人的真实配置（**不要提交**，被 `.gitignore` 忽略） |
| `_stop_console.ps1` | 关闭逻辑 |
| `_help_stop.txt` | 关闭时的中文提示 |
| `jobs.json` | 运行时自动生成，记录本控制台提交过的作业（被忽略） |
| `server.port` / `server.pid` | 运行时临时文件（被忽略） |

---

## 给仓库维护者

推送到 GitHub 前，确认个人配置没有被带入版本库：

```cmd
git status --short
git check-ignore -v config.json
git ls-files
```

- `git ls-files` 里应只有程序、README、启动脚本和模板，不应出现 `config.json`。
- `config.json`、`jobs.json`、`server.port`、`server.pid` 都应在 `.gitignore` 中。
- 不要把私钥、`-cert.pub`、口令 `.txt`、任何真实账号放进仓库。
- 模板 `config.example.json` 中的 `user`、`remote_root` 必须保持占位值。
- 如果仓库公开，建议同时补一份 `LICENSE`。
- 首次推送示例：

```cmd
git remote add origin <你的 GitHub 仓库地址>
git push -u origin main
```
