# PSD Shelf

在本机浏览 PSD 和 PSB 画板的原型。选取文件夹后，画布保留同一文件内的画板相对位置，并把不同文件分区排列。可以拖动平移、滚轮缩放，或从侧栏跳到某个文件或画板。右下角的缩放比例按钮切换到 100%。

## 下载桌面测试版

从 [GitHub Releases](https://github.com/leekiara1215/PSD-Shelf/releases) 下载 Apple 芯片 Mac 的 DMG。打开磁盘映像，将 **PSD Shelf.app** 拖到「应用程序」。启动后使用「选取文件夹」或 `⌘O`。

测试包面向 macOS 14 及以上，内置 Python 运行环境。此版本使用本地临时签名，尚未通过 Apple 公证。通过浏览器下载后，Gatekeeper 可能拦截首次启动，详见 [Apple 的应用打开说明](https://support.apple.com/zh-cn/102445)。

## 运行网页原型

在仓库目录执行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m psd_shelf.server --open
```

服务只监听 [127.0.0.1:8765](http://127.0.0.1:8765/)。可在应用内使用「选取文件夹」，也可以输入路径并点击「扫描」。命令行可接收一个起始文件夹。扫描会进入子文件夹，源文件以只读方式打开。运行时不需要 Photoshop 或网络连接。

## 构建 macOS 安装包

在装有 Xcode 命令行工具的 Apple 芯片 Mac 上，按上节创建虚拟环境，然后执行：

```sh
.venv/bin/python -m pip install -r requirements-build.txt
scripts/build_macos.sh
```

生成的 DMG 和 SHA-256 校验文件在 `dist/`。AppKit 窗口内嵌 WKWebView，启动私有的本地预览服务，退出应用时会结束服务和解码进程。

## 读取和缓存

- 索引只读取文件头、画板、缩略图偏移等元数据，跳过图层像素。没有画板的文档按整张图排列。
- RAW 直接读取对应行内的像素范围，RLE 通过行偏移表定位。ZIP 和 ZIP + 预测在单一后台进程中分块解压，把预览所需通道写入临时文件。
- OpenSeadragon 只为当前视口请求对应层级的 256 像素瓦片。后端限两个瓦片解码并发，内存中的编码瓦片缓存为 16 MiB。
- ZIP 临时缓存默认最多 16 GiB，可以用 `--cache-gib` 调整，或用 `--cache-dir` 指定放置缓存的磁盘目录。切换或重新扫描文件夹会丢弃前一个索引及其缓存，正常退出也会清理。
- 预览依赖文档已保存的合成像素，支持 8／16／32 位 RGB 和灰度。缺少合成图或颜色模式不支持时，仍会显示可读取的画板位置和原因。画板超出合成图的部分显示为透明。合成预览中已经叠在一起的内容也会出现在裁出的画板像素里。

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

脚本从提交文件夹开始计时，等待两块画板分别绘制一张概览瓦片，然后驱动滚轮缩放和 100% 缩放下的拖动。浏览器内存是隔离的无头 Chrome 渲染进程 RSS 采样总和，帧间隔取自 `requestAnimationFrame`。冷启动指应用尚无临时预览缓存，操作系统文件缓存可能存在。

格式依据 [Adobe PSD／PSB 格式规范](https://www.adobe.com/devnet-apps/photoshop/fileformatashtml/)。前端内置 OpenSeadragon 6.1.1，许可证见 `psd_shelf/static/vendor/OpenSeadragon-LICENSE.txt`。
