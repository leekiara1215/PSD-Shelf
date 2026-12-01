# PSD Shelf

在本机浏览 PSD 和 PSB 画板的原型。选取文件夹后，画布保留同一文件内的画板相对位置，并把不同文件分区排列。可以在侧栏搜索并定位全部画板。选中画板后，桌面版可通过「在 Photoshop 中打开」打开该画板所在的源文件。

## 下载桌面测试版

从 [GitHub Releases](https://github.com/leekiara1215/PSD-Shelf/releases) 选择对应平台的安装包。

- **macOS Apple 芯片**。下载 `macos-arm64-adhoc.zip`，解压后将 **PSD Shelf.app** 拖入「应用程序」。需要 macOS 14 或更新版本。测试包采用本地临时签名，尚未通过 Apple 公证。首次启动若被 Gatekeeper 拦截，参见 [Apple 的应用打开说明](https://support.apple.com/zh-cn/102445)。
- **Windows x86_64**。运行 `windows-x86_64-setup.exe`，安装后从「开始」菜单打开 PSD Shelf。需要 64 位 Windows 10 或 Windows 11。安装器会检测 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/#download-section)。已安装时直接继续，缺少时联网从微软下载安装。

两种安装包都内置 Python。启动后选取一个设计文件夹，或把文件夹直接拖进桌面窗口，即可浏览其中的 PSD 和 PSB。

## 运行网页原型

在仓库目录执行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m psd_shelf.server --open
```

服务只监听 [127.0.0.1:8765](http://127.0.0.1:8765/)。可在应用内使用「选取文件夹」，也可以输入路径后按回车切换目录。「打开路径」会在系统文件管理器中打开路径栏显示的文件夹。路径栏的下拉列表可切换到以前访问过且仍然存在的目录。桌面版会跨重启保存历史，网页原型可用 `--persistent-cache` 保留历史。命令行可接收一个起始文件夹。扫描会进入子文件夹，源文件以只读方式打开。运行时不需要 Photoshop 或网络连接。

## 构建桌面安装包

推送 `v*` 标签会触发 GitHub Actions 的 **Build desktop packages**，分别在 macOS 和 Windows 构建。也可手动运行工作流，从该次运行的 Artifacts 下载安装包及其 SHA-256 文件。

### macOS Apple 芯片

在装有 Xcode 命令行工具的 Apple 芯片 Mac 上，按上节创建虚拟环境，然后执行：

```sh
.venv/bin/python -m pip install -r requirements-build.txt
scripts/build_macos.sh
```

在 `dist/` 生成 `PSD-Shelf-<版本>-macos-arm64-adhoc.zip` 和同名 `.sha256`。ZIP 解压后直接得到 `PSD Shelf.app`。

### Windows x86_64

在装有 x86_64 Python 3.12 和 Inno Setup 6.3 或更新版本的 Windows 上运行：

```powershell
py -3.12 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-build.txt
./scripts/build_windows.ps1
```

在 `dist/` 生成 `PSD-Shelf-<版本>-windows-x86_64-setup.exe` 和同名 `.sha256`。若 Inno Setup 使用自定义安装位置，给脚本传入 `-InstallerCompiler` 和 `ISCC.exe` 的完整路径。

## 画布操作

- 选中画板后，可从预览状态区在 Photoshop 中打开源 PSD 或 PSB。Windows 默认查找已注册的 Photoshop 和 Adobe 的常用安装目录。可在按钮旁的「设置」中选择包含 `Photoshop.exe` 的文件夹，或恢复自动检测。手动选择的目录优先使用。

- 在路径下拉菜单置顶常用项目。侧栏可同时按画板名、子目录、尺寸、文件格式、修改时间和预览状态筛选，列表与画布同步。
- 选中画板后，点画布上方的「对比」固定第一张。选中另一张，再点「与当前画板对比」。返回画布后可以移除其中一张并换入新画板。对比时两侧可分别适合窗口、一起回到 100%，或联动平移和缩放。低清预览会在相应一侧标出。
- 用画布上方的「收藏」或「加入集合」保存所选画板。左栏「收藏与集合」可浏览、定位、改关联和移除记录。桌面收藏保存在「应用程序支持」目录，清理预览缓存后仍可恢复。
- 点画布上方的「导出」，在右侧面板选择当前画板或批量选择。单张 PNG 可保存或复制。批量选择可在左栏跨文件勾选至多 24 张，输出逐张 PNG 或网格图 ZIP，也可单独保存 Markdown 交接清单。清单包含源文件相对路径、画板序号、原始尺寸与位置。参考图最长边 2048 px，导出详情会标出低清、裁切与无可用预览的画板。
- `H` 切换抓手，按住空格临时平移。滚轮和双指滑动默认平移。
- `Z` 切换缩放工具，点击放大，按 `⌥` 点击缩小，左右拖动连续缩放。也可以用 `⌥` 加滚轮、触控板捏合，或启用画布下方的「滚轮缩放」。
- `⌘+` 和 `⌘−` 逐级缩放，`⌘0` 适合选中的画板或总览，`⌘1` 恢复原始比例。画布上的「总览」始终显示全库。

## 读取和缓存

- 桌面版打开上次的索引，再在后台检查路径和文件版本。点击「刷新」或按 `⌘R` 可主动检查变动，进度按实际检查的文件数更新。
- 切回 PSD Shelf 时会后台检查当前项目。侧栏「项目变更」保留最近一次有变更的结果，列出新增、更新、移除和待确认的文件。保存中或读取失败的文件会短暂重试，期间不会用旧预览冒充新版本。
- 新增或变更的文件才重新解析，删除的文件从索引移除。同一文件共享合成图，修改 PSD／PSB 时，该文件的画板预览随源文件版本更新。其余文件复用原索引和瓦片。
- 总览按可见范围更新，每个视口最多挂载 48 个细节画板。侧栏只生成当前可见的行。RAW 和 RLE 按需读取像素，ZIP 由单一后台进程分块解压。后台最多并行生成两块瓦片。
- 桌面缓存位于 `~/Library/Caches/PSD Shelf/Library`。编码瓦片数据预算为 8 GiB，ZIP 合成缓存默认为 16 GiB，两者分别淘汰较旧内容。命令行用 `--persistent-cache` 指定可跨重启保留的目录，用 `--cache-gib` 调整合成缓存预算。
- 预览依赖文档已保存的 8／16／32 位 RGB 或灰度合成图。超过 ZIP 磁盘预算时，优先显示已有低清瓦片或内嵌缩略图。有完整分辨率预览时，画板超出合成图的区域显示为透明。

## 复现超大 PSB 测试

下列命令生成两块画板、解压后 3 GiB 像素的合成 PSB。样本生成也按块工作：

```sh
.venv/bin/python scripts/make_fixture.py .samples/stress/32768-square.psb
.venv/bin/python scripts/make_fixture.py .samples/stress-raw/32768-raw.psb --codec raw
```

打开样本目录即可检查两块画板。ZIP 文件的侧栏会显示后台解码用时和进程峰值 RSS。为了额外记录浏览器缩放和拖拽帧间隔，可在空白服务上运行脚本。脚本使用本机 Chrome，路径可用 `CHROME_PATH` 覆盖：

```sh
.venv/bin/python -m psd_shelf.server --port 8766
```

在另一个终端执行：

```sh
benchmark_deps=$(mktemp -d)
npm install --prefix "$benchmark_deps" playwright-core
NODE_PATH="$benchmark_deps/node_modules" node scripts/benchmark.cjs http://127.0.0.1:8766/ .samples/stress
```

脚本从提交文件夹开始计时，等待两块画板分别绘制一张概览瓦片，然后驱动 Option 滚轮缩放和 100% 缩放下的拖动。浏览器内存是隔离的无头 Chrome 渲染进程 RSS 采样总和，帧间隔取自 `requestAnimationFrame`。冷启动指应用尚无临时预览缓存，操作系统文件缓存可能存在。

格式依据 [Adobe PSD／PSB 格式规范](https://www.adobe.com/devnet-apps/photoshop/fileformatashtml/)。前端内置 OpenSeadragon 6.1.1，许可证见 `psd_shelf/static/vendor/OpenSeadragon-LICENSE.txt`。
