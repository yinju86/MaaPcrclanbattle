<!-- markdownlint-disable MD033 MD041 -->
<p align="center">
  <img src="assets/resource/kyouka.ico" width="128" alt="MaaPcrclanbattle">
</p>

<div align="center">

# MaaPcrclanbattle

**公主连结国服 · 会战 SET / UB 轴自动脚本生成器**

基于 **[MaaFramework](https://github.com/MaaXYZ/MaaFramework)** 图像识别驱动，图形界面 + 命令行双入口

</div>

---

## 这是什么

把会战轴（谁在什么时间点开哪个 SET / UB）录进工具，生成一份 MaaFramework 能直接执行的脚本，
再由工具自带的执行面板把关卡里的 SET 开关和 UB 点出来 —— 不需要再另外装 MFAWPF。

- **纯图像识别**，不读内存、不修改游戏 —— **但是怕就别用**
- **仅支持 1280\*720 分辨率**，模拟器/设备请按这个设置
- 交流 QQ 群：**532774716**

## 三种模式

在「轴生成 / 分享码…」窗口的菜单「模式切换」里三选一，互斥：

| 模式 | 干什么 | 输入 | 产出的分享码 |
|---|---|---|---|
| **开关SET模式** | 按时间点开关角色的 SET / auto | 表格，一行一个时间点 | `轴名:base62码!延时表` |
| **单次UB模式** | 按顺序点 UB、等倒计时、卡帧目押 | 一段操作流水文本 | `轴名#指令串#五个角色名` |
| **AI识别模式** | 直接贴轴图，自动识别成上面两种 | 一张轴图（截图/图片文件） | 同上，自动判断类型 |

三种模式产出的脚本格式一致，都是写进 `resource/pipeline/*.json` 并注册到 `interface.json`。

## 快速开始

### [单UB视频演示](https://www.bilibili.com/video/BV1FUgXzoE7M/)
### [开关set视频演示](https://www.bilibili.com/video/BV1uiyMY4EnJ/)
### [最简化视频演示](https://www.bilibili.com/video/BV1k1QUBqEV8/)

### 0. 下载最新 [Release 包](https://github.com/yinju86/MaaPcrclanbattle/releases)

### 1. 点「轴生成 / 分享码…」，把轴录进去

轴可以手打，也可以直接粘一条分享码（见下面的「分享码」一节），
还可以在 AI 识别模式里贴一张轴图让模型帮你填。

### 2. 一键导入分享码（可选）

网上现成的轴大多以分享码形式流传，详见 [分享地址](https://docs.qq.com/sheet/DU2NHdnlNalFqdVZz)。
把码粘进「分享码」框 → 点「读取分享」，表格/文本区会自动还原，脚本也会一并生成。

### 3. 进预备挑战界面，需要提前自行选人

先选好队伍进模拟战再退出，让游戏停在预备挑战界面。**本工具不负责自动选人。**

也可以直接从**暂停界面**开始（V4.0.1 起）：脚本开场多认一条 `fh.png`（暂停界面的返回按钮），
命中就先点掉它，再接着开 auto / 开连击，不必每次都退回预备挑战界面。

### 4. 在执行台里派发脚本

打开工具就是**执行台**，从左到右分三栏：

- 左侧是设备卡（多开模拟器会各占一张，可以同时跑），点选一台作为派发目标；
- 中间是按 BOSS 分组的轴库，支持搜索和 BOSS 标签筛选；
- 右侧是所选设备的执行详情，下半区可在日志和调试之间切换。

点中一台设备 → 在轴库选一条轴 → 点底部 **「派发至 xxx」**（或**双击**轴）就开始跑。
同一台设备同一时间只跑一条轴，不同设备之间互不影响。

派发栏多了一个 **余刀** 勾选框和秒数输入框（默认 `90`）：
- 不勾选：按脚本原本的时间点跑（沿用生成时填的余刀值）；
- 勾选并填秒数：派发时把整条原生轴（开关SET / 单次UB）的时间点整体平移对齐，**不用重新生成脚本**；
- 填的不是 `90` 秒时，派发前会再弹一次确认框，避免误按；`90` 秒 = 完整 1:30 轴。

补刀后同一份脚本可以直接复用。ATL 轴也支持勾选：填的秒数会作为 ATL 的「战斗秒数」
（当前画面倒计时）传给 ATL 轴执行。

轴生成、分享码解码这些改成低频操作了：点右上角 **「轴生成 / 分享码」** 打开原来的生成窗口。

> 4.2 起执行链路内置了，不再需要 MFAWPF.exe 和 .NET 8 桌面运行库。

## 执行台

| 区域 | 用法 |
|---|---|
| 设备卡 | 显示状态（未连接/连接中/加载资源/就绪/运行中/异常）、当前轴、完成/失败统计；卡上的「停止」只停当前这条轴，ADB 地址悬停可见 |
| 轴库 | 按轴名开头的 BOSS 编号分组（`D4 34067W` → D4），带搜索框和 BOSS 筛选标签；认不出的归到「未分组」，长轴名省略显示、悬停看全名 |
| 设备详情 | 显示所选设备的当前轴、最近节点和提示、完成/失败统计；「停止当前设备」只停这一台 |
| 日志 / 调试 | 右侧下半区切换：日志按设备名加前缀汇总；调试页可选设备、截图（可每秒自动刷新）、点画面直接点设备、按节点名查 pipeline 定义。执行中的设备要先停止再调 |

「全部停止」会先弹窗确认，再把所有设备当前这条轴停掉。

### 调试模式（保存识别截图）

在右侧「调试」页**手动勾选「调试模式」**后，执行轴时会在 OCR 识别出倒计时后开始持续保存
截图，直到识别 UB 成功的那一帧为止；文件保存到 `debug/clicks/`，不额外显示、不刷日志。
文件名格式为：

```
轴名_识别秒数_<N>ub_HHMMSS-mmm.png
```

例如 `D4_34616W_124_0ub_011150-887.png`（文件名不写「分/秒/号」汉字，时间戳只保留时分秒+毫秒）。

- 每次启动都重置为关闭，不记上次的勾选；
- 对已经连着的设备立刻生效，不用重连；
- PNG 编码和写盘在后台线程，开着也不拖慢出刀时序；
- 调试页的「截图目录」按钮可以直接打开 `debug/clicks/`。

## 使用方法详解

### 开关 SET 模式（表格）

表格五列：**时间 / ?号位UB后 / 状态 / 操作 / 延时(秒)**

- **时间**：游戏里倒计时读到的秒数，按 3 位填，例如 `1:11` 填 `111`、`56` 填 `056`；
  第一行填**初始状态**
- **?号位UB后**：这一行是谁的 UB 后面（时点）。写「普攻后 / BOSS」这类无角色触发的行填 `0`，
  卡帧行选「卡帧」
- **状态**：1~5 号位的开关勾选框，外加一个 auto 勾选框
- **操作**：行尾的添加/删除按钮
- **延时(秒)**：这一行之前额外等多久

右上「余刀剩余时间」默认 130。补刀（半路进刀）时填当前的剩余秒数，
工具会把轴上的时间点整体平移对齐。脚本会记住生成时的原始轴，之后在**执行台派发时**
也可以重新填写余刀剩余时间，直接按新值平移运行（不必重新生成）。

### 单次 UB 模式（文本）

一行一步，按顺序写操作，支持这些写法（一行里可以连写多个）：

| 写法 | 含义 |
|---|---|
| `角色名` | 点该角色的 UB |
| `角色名AUTO` / `角色名(auto)` | 开 auto 等它自动 UB，完了自动关 |
| `卡帧` / `目押` / `押` / `唱名` / `速压破甲` | 卡帧，游戏里会提示「自行目压」 |
| `延时N` / `N秒` | 延时 N 秒 |
| `s120` | 等倒计时读到 1:20 |

「使用角色」框里**按 1→5 号位顺序**填 5 个角色名，用空格隔开，必须和轴里出现的名字一一对应。
单次UB 同样受「余刀剩余时间」影响：所有 `sMSS` 等待点会整体平移，平移后不足 1 秒的等待自动跳过；
派发时也可在执行台重新指定。

### AI 识别模式（贴图出码）

菜单「模式切换」→ **AI识别模式**，面板从上到下：

1. **接口地址 / 模型 / API Key** —— 改完 0.6 秒自动存到程序目录的 `ai_config.json`，下次打开自动回填
2. **队伍号位顺序** —— 识别后自动填入，按 1→5 号位、空格分隔
3. **图片区** —— 三种入图方式：把图**拖进来**、按 **Ctrl+V 粘贴截图**（焦点在哪都行）、点「选择图片…」
4. **识别并填充** —— 调模型识别，自动判断是 SET 还是单UB，切到对应模式、填好表格或文本区，
   分享码直接进「分享码」框
5. **识别后自动生成脚本** —— 勾上就连脚本一起生成，不勾只填不写盘

接口按 **OpenAI 兼容格式**发（`{接口地址}/chat/completions`），图片走 `image_url` 的 base64 data URL，
所以只要模型支持读图就能用。

**默认走 DeepSeek**：`https://api.deepseek.com` + `deepseek-flash`（原生多模态，直接吃图片）。
换成官方 OpenAI、通义 `https://dashscope.aliyuncs.com/compatible-mode/v1`、智谱等都行，
填上对应的地址、模型名和 Key 即可。

> ⚠️ 两点务必留意
>
> 1. `ai_config.json` 里存的是**明文 API Key**，已加进 `.gitignore`，别手动塞进仓库。
> 2. **SET 的「时点」完全由「队伍号位顺序」推算**，而轴图里的角色顺序（尤其标题里那个）
>    未必等于工具内的号位顺序。识别完请核对一遍这一栏，改了会自动重算时点并刷新分享码。

### 分享码

一条码对应一条轴，粘进「分享码」框点「读取分享」即可还原。「一键分享」把当前轴导出成码。

| 类型 | 格式 | 说明 |
|---|---|---|
| 开关SET | `轴名:base62码!延时表` | 每行 6 位十进制（时间3位 + 时点1位 + 6 个开关压成 2 位）转 base62 定长 3 字符，首尾相接；`!` 后面是延时表 `行号-秒数` |
| 单次UB | `轴名#指令串#五个角色名` | 指令串：`1`~`5` 点该号位 UB、`aN` 开 auto、`dN` 延时、`sMSS` 等倒计时、`k` 卡帧 |

轴名前 5 位若是纯数字（例如 `12345E5`），是 **UB 亮条偏移标记**，也可以用菜单「UB偏移 → 偏移量设置」改。

> 分享码本身没有校验和，被截断也可能「解成功」却解出一条错的轴 —— 复制时注意别漏字。

### 其它菜单

| 菜单 | 作用 |
|---|---|
| 脚本管理 → 管理脚本 | 列出/删除已生成的脚本 |
| 脚本管理 → 清空屏蔽列表 | 让被删掉的轴重新参与自动同步 |
| 帮助 → 使用说明 / 关于 | 打开本文件 / 看版本号 |
| 清空内容 → 清空所有内容 | 清空当前轴 |
| 获取在线内容 → 获取在线轴 | 从腾讯文档分享表拉取并生成脚本（已存在的会跳过） |
| 识别速度 | 快速 100 / 中速 200 / 慢速 300，机器差就选快速 |
| UB偏移 → 偏移量设置 | 调整 UB 亮条的识别位置 |

每次生成脚本时，当前分享码都会追加写进程序目录的 `自动保存的分享码.txt`。

### 在线轴自动同步

在线轴来自腾讯文档的 [set轴分享码分享](https://docs.qq.com/sheet/DU2NHdnlNalFqdVZz)，
**不再依赖人工维护的镜像**（早期版本拉的是 GitHub gist，已移除）。

- **启动时静默同步一次**：程序打开 2 秒后后台拉一遍，成功失败都不弹窗，只往控制台打一行；
  30 分钟内重复启动不会重复请求（腾讯文档对同 IP 有频率限制）。
- **只认当月工作表**：按当前月份算出表名（如 `26年10月`），和表格当前打开的那张比对，
  对不上就不拉——避免把上月/历史的轴当成当月轴灌进来。
- **取数兼容两种页面结构**：腾讯文档 2026-11 改版后把整表文本从 `flyweight.texts`
  池挪到了 SSR 渲染指令里（`["q",["文本",…]]`，池子变成空数组），
  脚本先试旧结构、取不到再走渲染指令，两种页面都能出码。
- **手动删除 = 拉黑**：在「管理脚本」里删掉的轴会记进 `不自动获取的轴.txt`，
  之后同步不会再把它拉回来；想恢复就「清空屏蔽列表」或直接删掉文件里对应那行。
- **同名脚本直接跳过**：只要已有同名脚本就不再生成，绝不覆盖。
  比对时忽略大小写（Windows 文件名不区分大小写，`35769W` 和 `35769w` 是同一个文件）
  并忽略前 5 位偏移前缀；判断依据既看 `interface.json` 注册表，也看
  `resource/pipeline` 里已有的 `.json`。同一批里出现重复的轴也只生成一次。
  如果文件在但注册丢了（比如 `interface.json` 被重置），会自动补登记，不重新生成。
- **限流兜底**：取数失败时自动回退到 `在线轴缓存.json`（最多 7 天），
  确保断网/被限流时脚本列表不会被清空。

> 表格只对「获得链接的人可查看」且是**上次打开**的那张工作表下发数据，
> 所以换月后如果拉不到，先在浏览器里打开一下当月表。

分享码单元格里写的是「轴名标签 + 码体」连在一起的一整串，例如
`D5光物理35696w#...#水银 机菜 光裁 机娘 水蕾姆`、`D1浮城-开关set-42302w:wg...`。
编辑器的富文本分段会把标签和码体拆成相邻两段，同步时会自动把标签补回轴名前，
所以生成的脚本名和表格里看到的一致（**不会再被当成「前 5 位数字偏移」剥掉**）。

## 命令行接口（exe 也可以被调用）

打包出来的 `generator.exe` 同时也是个命令行工具，**不带任何参数运行**才是打开图形界面：

```bash
# 把分享码解成可读轴表（自动识别 SET / 单次UB）
generator.exe decode "D4 34067W:wgpsXuql8ezlbxgaMK!"

# 导入分享码，往安装目录的 resource/pipeline 里生成脚本
generator.exe import "D4 34067W:wgpsXuql8ezlbxgaMK!" --out .\install
generator.exe import "码" --out .\install --speed 100      # 快速识别
generator.exe import "码" --no-script                       # 只解码，不写盘

# 调 AI 识别一张轴图（用 ai_config.json 里配好的接口）
generator.exe image 轴图.png --out .\install

# 连设备执行已生成的脚本（不需要开界面）
generator.exe run --out .\install                     # 不带 --task 时列出可用脚本
generator.exe run --out .\install --task 34067W       # 跑指定脚本
generator.exe run --out .\install --task 34067W --device 1 --timeout 600
generator.exe run --out .\install --task 34067W --remaining 110   # 补刀：按余刀剩余 1:10 平移原生轴

# 版本号
generator.exe version
```

| 参数 | 说明 |
|---|---|
| `--out DIR` | 脚本目录，默认是程序所在目录（`resource/` 和 `interface.json` 就在那儿） |
| `--speed N` | 识别速度，默认 200（100 快速 / 200 中速 / 300 慢速） |
| `--no-script` | 只解码/只识别，不写脚本 |
| `--task NAME` | `run` 用：脚本名或 entry；不填则列出全部 |
| `--device N` | `run` 用：设备序号，默认 0（多开模拟器时用） |
| `--timeout N` | `run` 用：执行超时秒数，0（默认）表示不限 |
| `--remaining V` | `run` 用：原生轴的余刀剩余时间（130=1:30、110=1:10、56=0:56，也支持 `1:10`）；不填不修改 |
| `--report FILE` | 把输出同时写一份到文件 |

几点提示：

- exe 是 GUI 程序，从 **cmd / PowerShell** 调用时会自动附到父控制台，输出能正常看到；
  从别的程序（没有控制台）调用时输出看不到，请加 `--report` 把结果落到文件。
- 退出码：`0` 成功、`1` 运行失败、`2` 输入或环境有问题（错误信息会说明原因）。
- 也可以直接 `python generator.py <子命令>` 用，效果一样。

## 自带的 WorkBuddy skill

仓库里带了一个 [WorkBuddy](https://www.workbuddy.cn) Skill —— **轴图 / 轴表 → 分享码**，
位置在 `.workbuddy/skills/pcr-timeline-to-sharecode/`，Release 包解压后也有（`.workbuddy/skills/` 下）。

它和本工具的分工是：

- **skill** 负责「看图 → 抽出轴 → 算出分享码」，纯标准库脚本 + 反向自检，不依赖本仓库代码
- **generator.exe** 负责「拿到分享码 → 生成 Maa 脚本」，也就是上面命令行接口那部分

把解压出来的目录用 WorkBuddy 打开，它就会自动带上这个 skill；也可以把它复制到
`~/.workbuddy/skills/` 下当作个人 skill 用。

## 目录结构

```
├── generator.py            # 轴生成 / 分享码窗口，也是命令行入口
├── cockpit_ui.py           # 执行台：设备 / 轴库 / 执行详情三栏，多开并行、日志与调试
├── session.py              # 一台设备一个会话（线程），多开时互不影响
├── runner.py               # 执行器：连设备 / 加载资源 / 跑脚本（MaaFramework Python 绑定）
├── dll_guard.py            # 预加载新版 msvcp140，避开 PyQt5 自带的旧运行库
├── sync_tencent_sheet.py   # 在线轴取数：腾讯文档分享表 → 分享码（纯标准库，可单跑）
├── cli.py                  # 命令行接口（decode / import / image / run / version）
├── pipeline.py             # 生成 MaaFramework pipeline JSON（SET / 单次UB 两种）
├── sharecode.py            # 分享码编解码（base62）
├── install.py              # 打包安装目录（资源 / skill / README）
├── configure.py            # OCR 模型配置
├── check_resource.py       # 校验 resource 目录能否被 MaaFramework 加载
├── generator.spec          # PyInstaller 打包配置（带 maafw native 与 MaaAgentBinary）
├── assets/
│   ├── interface.json      # MaaFramework 接口定义
│   ├── requirements.txt    # Python 依赖（PyQt5 / Requests / maafw）
│   ├── config/             # MaaFramework 配置
│   └── resource/           # 识别模板图、pipeline 目录、图标
├── .workbuddy/skills/      # 自带的 WorkBuddy skill
└── .github/workflows/      # CI：打包 exe 并出 Release
```

运行时产物（不进仓库）：`resource/pipeline/*.json`、`interface.json`、`ai_config.json`、
`自动保存的分享码.txt`、`不自动获取的轴.txt`、`在线轴缓存.json`、`config/`、
`debug/clicks/`（调试模式保存的截图）、`install/`。

## 从源码构建

```bash
# 1. 拉代码（带子模块，OCR 模型在 MaaCommonAssets 里）
git clone --recursive https://github.com/yinju86/MaaPcrclanbattle.git
cd MaaPcrclanbattle

# 2. 装依赖（需要 Python 3.12；maafw 的 wheel 自带 MaaFramework native 与 MaaAgentBinary）
pip install -r assets/requirements.txt

# 3. 直接运行界面（调试用，不需要打包）
python generator.py

# 4. 打安装目录（资源 + skill + README）
python install.py v4.2.0

# 5. 打包并放进安装目录（用 spec，别用 --onefile）
pip install pyinstaller
pyinstaller --noconfirm generator.spec
cp -r dist/generator/. install/
```

不想本地折腾的话：**打一个 `v*` 标签推上去**，GitHub Actions 会自动跑上述流程并发布 Release
（见 `.github/workflows/install.yml`）。

## 注意事项

1. 尾刀继续借人可能需要自己点确定
2. 最好设置二倍速，不支持四倍速
3. 支持 bossub 后，需要自己设定读秒后延迟时间（现实时间）
4. 虽然设定了最后自己按暂停，但是还是有滑刀风险
5. 提示「应用程序无法正常启动」时，多半是电脑缺少 VC++ 运行库；发布包里已经带了
   `msvcp140.dll` / `vcruntime140.dll`，仍然报错就装一下
   [vc_redist](https://aka.ms/vs/17/release/vc_redist.x64.exe)。

## 常见问题

**识别不准 / 卡在某一步**
检查分辨率是不是 1280\*720、游戏是不是二倍速；菜单「识别速度」换成快速重试；
按提示关掉角色的属性动画和多目标动画。

**AI 模式报「模型只返回了思考过程、没有正文」**
这类模型（DeepSeek 默认开思考）把 token 全用在推理上了。工具已经对 DeepSeek 自动关闭思考模式，
换成别的厂商模型时如果遇到，把 `max_tokens` 调大或改用能关思考的模型。

**分享码解出来的轴不对**
多半是复制时截断/漏字。SET 码正文长度必须是 3 的倍数，命令行会提示；界面里请重新复制一遍。

**单次UB 生成出来点错人**
「使用角色」的顺序必须和轴里 1→5 号位一致，名字也要完全一样（含昵称写法）。

**「执行台」里设备列表是空的**
模拟器还没启动、ADB 没打开，或者 ADB 被别的程序（另一个 MAA 项目、Android Studio）占着。
先把模拟器开起来，再点「扫描设备」。

**「执行台」里轴列表是空的**
列表读的是 `interface.json` 的 task，只有用「生成脚本」生成过的轴才会出现在里面。
生成完关掉生成窗口，列表会自动刷新（也可以点「刷新轴」）。

**派发后一直卡在「连接中」**
卡上的状态会告诉你卡在哪一步：连接中 = ADB 没通；加载资源 = OCR 模型/脚本有问题。
把日志页打开看具体报错。

**执行时提示「加载 MaaFramework 失败」**
源码运行先 `pip install -r assets/requirements.txt`；用发布包的话，确认
`generator.exe` 旁边的 `_internal` 目录还在（整个文件夹一起拷，别只拷 exe）。

## 鸣谢

本项目由 **[MaaFramework](https://github.com/MaaXYZ/MaaFramework)** 强力驱动！
4.2 之前的执行界面由 **[MFAWPF](https://github.com/SweetSmellFox/MFAWPF)** 提供，
现在换成了自带的执行台（`cockpit_ui.py` + `session.py` + `runner.py`）。
识别用的公共资源来自 [MaaCommonAssets](https://github.com/MaaXYZ/MaaCommonAssets)。

## 开源协议

[MIT](LICENSE)
