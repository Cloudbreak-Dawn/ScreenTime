# ScreenTime · Windows 前台使用时长统计

类似手机「数字健康」：只记录**前台窗口**用了多久，后台 / 空闲 / 锁屏一律不计。  
按天 / 周 / 月 / 年查看应用与窗口标题，点柱子或日期就能钻到当天明细。  
数据只写本机 SQLite，不联网、不上传、不需要账号；窗口标题可以一键关闭。

> **极致轻量（Argus 实测）**：采集器后台常驻 69 分钟只花 0.5 秒 CPU（约 **0.0%**）、工作集 **约 19 MiB**、磁盘/网络/GPU 占用均为 **0**；纯 Python 标准库，无第三方依赖、无 Electron、无后台服务，数据就是本地一个 SQLite 文件。

![看板示意](docs/screenshot.png)

> 截图使用内置示例数据（`设置 → 示例数据`）生成，不含任何真实记录。

---

## 完整说明

### 功能

| 视图 | 内容 |
|---|---|
| **今日** | 24 小时堆叠/高亮时间轴、应用排行、标题明细（聊天对话 / 项目名）、`‹ ›` 切上一天下一天 + 「今日」按钮 |
| **本周** | 每天使用时长的柱子，**点柱子直接看当天明细** |
| **本月** | 三栏：应用排行 / 日历热力 / 当月每日时长柱状图，点日期或柱子进当天 |
| **本年** | 12 个月柱子，点柱子进当月 |

其它：

- 采集器常驻低开销（每 2 秒查一次前台窗口），应用切换和每 30 秒落盘
- 空闲超过阈值（默认 2 分钟）、锁屏、非白名单应用一律不计
- 全屏游戏/视频可豁免空闲判定（`fullscreen_exempt`）
- **空闲豁免**：右键（「已加入」/「预设」页）软件可切换「空闲豁免」——开启后它在前台时长时间无操作也继续计时（看视频 / 挂机听歌）；上限在「设置 → 空闲豁免上限」里填小时数（默认 2 小时，可填小数如 0.1 / 0.5 / 1），超过后照常暂停；示例配置里 PotPlayer / 网易云音乐 / 哔哩哔哩 默认开启，其他按需右键开启；锁屏始终不计
- **示例数据**一键开关，用 `exe='__sample__'` 与真实数据隔离，压缩器跳过示例行
- **白名单管理**：设置 → 白名单分四页——**已加入**（右键可重命名 / 移出，重命名会把历史记录一起改名，不会把同一个软件拆成两条）、**预设**（固定目录，不随自定义加入变化）、全部、未统计；白名单页底部有「取消 / 保存」，改完记得点保存
- **分组与分组统计**：应用可拖到自定义分组（底部「未分组」），分组可新建 / 重命名 / 删除；看板左侧列出「分组统计 · 今日 / 本周 / 本月 / 本年」的时长与占比
- **漏统计诊断**：不在白名单、但有前台使用的程序会单独记一份（只记 exe + 时长，不直接进正式统计），在「未统计」页一键加入；加入时会把之前累计的时长迁移进正式统计（看板可见），取消勾选后它会带着历史回到「未统计」（不保留上次的分组）、看板不再显示，重新加入后归入「未分组」
- 详细记录超过保留天数后自动压缩成「日 + 应用 + 小时 + 标题」
- 看板只在打开时启动，15 分钟无请求自动退出

### 快速开始

需要 Windows + Python 3.10+（推荐 3.12/3.13/3.14）。

```powershell
# 1) 可选依赖：中文应用名按拼音首字母分组（不装则中文名归到 # 组）
pip install -r requirements.txt

# 2) 开始记录（首次运行会自动从 config.example.json 生成 config.json）
python collector.py

# 3) 打开看板（也可以双击 打开看板.vbs，静默启动）
python server.py --open
```

开机自启 / 桌面快捷方式：

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -Action install    # 安装
powershell -ExecutionPolicy Bypass -File install.ps1 -Action status     # 查看状态
powershell -ExecutionPolicy Bypass -File install.ps1 -Action uninstall  # 卸载（保留数据）
```

> 默认用 `http://127.0.0.1:12138`，**不需要管理员权限**。
> 想用短域名访问，把 `config.json` 的 `host_alias` 改成如 `screentime.local`，再跑一次 `install`，脚本会提示提权写 hosts。

### 配置（`config.json`）

| 键 | 说明 | 默认 |
|---|---|---|
| `port` | 看板端口，只监听 127.0.0.1 | `12138` |
| `host_alias` | 浏览器访问用的主机名，`127.0.0.1` 表示不需要 hosts | `127.0.0.1` |
| `poll_seconds` | 采样间隔（秒） | `2` |
| `idle_seconds` | 无键鼠输入超过该值暂停计时 | `120` |
| `checkpoint_seconds` | 长会话落盘间隔 | `30` |
| `record_title` | 是否记录窗口标题（关掉则不保存任何标题文本） | `true` |
| `detail_retain_days` | 详细记录保留天数，超期自动压缩 | `7` |
| `compression` | 压缩方案 A/B/C/D | `D` |
| `apps[]` | 白名单：`name`、`cat`、`match`（exe 完整路径子串）、`enabled`、`detail` | — |
| `exclude_exe` / `exclude_paths` | 排除名单 | 系统窗口 |

**加一个软件**：把它的 exe 路径片段（如 `\steamapps\common\Hades\Hades.exe` 里的 `hades`）写进 `apps[].match`，保存后在设置里刷新即可。想让它支持「展开标题明细」，加 `"detail": true`。

### 目录结构

```
ScreenTime/
├─ collector.py          采集器（pythonw 常驻）
├─ server.py             看板服务 + 设置接口（读取 web/ 静态文件）
├─ web/
│  ├─ index.html         页面模板（零构建，由 server.py 拼装）
│  ├─ style.css          样式
│  └─ app.js             看板前端逻辑
├─ merge.py              压缩 / 清理
├─ demo_data.py          示例数据（虚构，与真实数据隔离）
├─ config.example.json   配置模板（首次运行复制成 config.json）
├─ install.ps1           安装 / 卸载 / 状态
├─ 打开看板.vbs           静默启动器（ASCII，无黑框）
├─ ScreenTime.ico        图标
├─ scripts/ui_smoke.mjs  开发用 UI 冒烟脚本（ego-browser，可选）
├─ data/usage.db         数据库（.gitignore，不提交）
└─ tests/                单元测试
```

### 数据与隐私

- 数据库：`data/usage.db`（SQLite，WAL 模式）。**这个文件包含你的窗口标题，不要提交、不要分享。**
- 窗口标题可能包含聊天对象、项目名、网址。介意隐私时：
  1. 设置里关闭「记录标题」（`record_title: false`），采集器不再写入标题；
  2. 或在 `apps[]` 里给敏感应用去掉 `detail`，只统计时长不展开明细；
  3. 或直接把该应用从白名单移除。
- 看板只监听 `127.0.0.1`；写接口会校验 `Origin`/`Referer`，只接受本机页面，防止其它网页跨站清空数据。
- 清除数据接口额外要求 `confirm: "DELETE"`，前端已内置二次确认。

### 压缩方案

| 方案 | 保留维度 | 一年约 |
|---|---|---|
| A | 日 + 应用 | 0.5–1 MB |
| B | 日 + 应用 + 标题 | 1.5–2 MB |
| C | 日 + 应用 + 小时 | 6–10 MB |
| **D（默认）** | 日 + 应用 + 小时 + 标题 | 12–20 MB |

压缩在采集器启动时和每小时检查一次，只处理早于 `detail_retain_days` 的记录；跨零点的会话会按自然日 00:00 切开写入。

### 已知限制

- 只统计「有焦点窗口的进程」；个别反作弊独占全屏的游戏可能被记为启动器
- UWP 应用通过 `ApplicationFrameHost` 解析子进程，少数仍显示宿主名
- 压缩后只能看「日 / 小时 / 标题」汇总，看不到单次会话的具体起止
- 全屏豁免开启时，全屏挂机（如暂停的视频）会继续计时

### 开发

```powershell
python -m py_compile collector.py server.py merge.py demo_data.py   # 语法检查
python -m unittest discover -s tests -v                              # 单元测试
```

测试覆盖：跨零点会话拆分、示例数据隔离、压缩按天切片、配置原子写、明细开关。CI 在 Windows 上跑 Python 3.10 / 3.12 / 3.14。

**UI 冒烟（可选，本地）**：装了 [ego-browser](https://github.com/CitroLabs/ego-browser) 后，先 `python server.py --open`，再跑

```powershell
ego-browser nodejs -e "await import('file:///E:/XJLC/AI/Product/ScreenTime-public/scripts/ui_smoke.mjs')"
```

脚本只读操作（不点保存 / 清除数据），覆盖：四个页签渲染、切天箭头、键盘切换页签、日历格子点击、设置弹层语义与 Esc 关闭、白名单四页、页面零报错。路径按你的实际目录改。这是开发工具，不是运行依赖。

### 反馈与问题

- **Bug / 功能建议**：优先到 [Issues](https://github.com/Cloudbreak-Dawn/ScreenTime/issues) 提交，附上 Windows 版本、Python 版本、复现步骤和截图，处理最快。
- **隐私相关问题**（数据误记、标题不该被记录等）或不便公开的内容：发邮件到 `Cloudbreak_Dawn@163.com`。
- 提 Issue 前先搜一下是否已有同类问题；**不要贴含真实窗口标题的截图**（那会泄露你自己的隐私——可先用「设置 → 示例数据」生成一张干净的图）。

### License

MIT，见 [LICENSE](LICENSE)。
