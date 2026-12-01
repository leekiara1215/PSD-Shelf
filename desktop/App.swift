import AppKit
import WebKit

@main
struct PSDShelf {
    static func main() {
        let application = NSApplication.shared
        let delegate = ShelfApp()
        application.delegate = delegate
        application.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { application.run() }
    }
}

final class CanvasWebView: WKWebView {
    var acceptsFolderDrop: (() -> Bool)?
    var onFolderDrop: ((String) -> Void)?
    private var draggingFiles = false
    private var draggedFolder: String?

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        clearFolderDrop()
        draggingFiles = sender.draggingPasteboard.types?.contains(.fileURL) == true
        guard draggingFiles else { return super.draggingEntered(sender) }
        guard acceptsFolderDrop?() == true,
              let urls = sender.draggingPasteboard.readObjects(
                  forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]
              ) as? [URL], urls.count == 1 else { return [] }
        var isDirectory: ObjCBool = false
        let path = urls[0].path
        guard FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory),
              isDirectory.boolValue else { return [] }
        draggedFolder = path
        evaluateJavaScript("setFolderDropActive(true)", completionHandler: nil)
        return .copy
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard draggingFiles else { return super.draggingUpdated(sender) }
        return draggedFolder != nil && acceptsFolderDrop?() == true ? .copy : []
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        if draggingFiles { clearFolderDrop() }
        else { super.draggingExited(sender) }
    }

    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard draggingFiles else { return super.prepareForDragOperation(sender) }
        return draggedFolder != nil && acceptsFolderDrop?() == true
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard draggingFiles else { return super.performDragOperation(sender) }
        defer { clearFolderDrop() }
        guard let path = draggedFolder, acceptsFolderDrop?() == true else { return false }
        onFolderDrop?(path)
        return true
    }

    private func clearFolderDrop() {
        draggingFiles = false
        if draggedFolder != nil {
            evaluateJavaScript("setFolderDropActive(false)", completionHandler: nil)
            draggedFolder = nil
        }
    }

    override func magnify(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        let y = isFlipped ? point.y : bounds.height - point.y
        Task { @MainActor [weak self] in
            _ = try? await self?.callAsyncJavaScript(
                "nativeMagnify(factor, x, y)",
                arguments: ["factor": max(0.01, 1 + event.magnification), "x": point.x, "y": y],
                in: nil, contentWorld: .page
            )
        }
    }
}

final class ShelfApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKDownloadDelegate,
                      WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    private var window: NSWindow!
    private var webView: CanvasWebView!
    private var startupView: WKWebView?
    private var startupError: NSTextField!
    private var openItem: NSMenuItem!
    private var server: Process?
    private var output: Pipe?
    private var startupData = Data()
    private var serverURL: URL?
    private var ready = false
    private var panel: NSOpenPanel?
    private var quitting = false
    private var downloadFiles: [ObjectIdentifier: URL] = [:]

    func applicationDidFinishLaunching(_ notification: Notification) {
        configureMenus()
        configureWindow()
        startBackend()
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        guard ready, panel == nil, !quitting else { return }
        Task { @MainActor [weak self] in
            _ = try? await self?.webView.evaluateJavaScript("scheduleFocusScan()")
        }
    }

    private func configureMenus() {
        let bar = NSMenu()
        let app = NSMenuItem()
        app.submenu = NSMenu()
        app.submenu?.addItem(withTitle: "关于 PSD Shelf", action: #selector(showAbout), keyEquivalent: "").target = self
        app.submenu?.addItem(.separator())
        app.submenu?.addItem(withTitle: "退出 PSD Shelf", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        bar.addItem(app)

        let file = NSMenuItem()
        file.submenu = NSMenu(title: "文件")
        openItem = file.submenu?.addItem(withTitle: "选取文件夹…", action: #selector(chooseFolder), keyEquivalent: "o")
        openItem.target = self
        openItem.isEnabled = false
        file.submenu?.autoenablesItems = false
        file.submenu?.addItem(.separator())
        let close = file.submenu?.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        close?.isEnabled = true
        bar.addItem(file)

        let edit = NSMenuItem()
        edit.submenu = NSMenu(title: "编辑")
        edit.submenu?.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.submenu?.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.submenu?.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.submenu?.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        bar.addItem(edit)
        NSApp.mainMenu = bar
    }

    @objc private func showAbout() {
        NSApp.orderFrontStandardAboutPanel(options: [.version: Bundle.main.object(forInfoDictionaryKey: "PSDReleaseVersion") ?? "0.1.0"])
    }

    private func configureWindow() {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.mediaTypesRequiringUserActionForPlayback = []
        configuration.userContentController.add(self, name: "chooseFolder")
        configuration.userContentController.add(self, name: "openInPhotoshop")
        configuration.userContentController.add(self, name: "shelfStartup")
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "copyReference")
        webView = CanvasWebView(frame: .zero, configuration: configuration)
        webView.registerForDraggedTypes([.fileURL])
        webView.acceptsFolderDrop = { [weak self] in
            guard let self else { return false }
            return self.ready && !self.quitting && self.window.attachedSheet == nil
        }
        webView.onFolderDrop = { [weak self] path in self?.scanFolder(path) }
        webView.navigationDelegate = self
        webView.translatesAutoresizingMaskIntoConstraints = false

        startupError = NSTextField(wrappingLabelWithString: "")
        startupError.alignment = .center
        startupError.textColor = NSColor(srgbRed: 0.188, green: 0.180, blue: 0.161, alpha: 1)
        startupError.font = .systemFont(ofSize: 15, weight: .medium)
        startupError.translatesAutoresizingMaskIntoConstraints = false
        startupError.isHidden = true

        let paper = NSColor(srgbRed: 248.0 / 255, green: 247.0 / 255, blue: 243.0 / 255, alpha: 1)
        let content = NSView()
        content.wantsLayer = true
        content.layer?.backgroundColor = paper.cgColor
        webView.underPageBackgroundColor = paper
        content.addSubview(webView)
        let splash = WKWebView(frame: .zero)
        splash.underPageBackgroundColor = paper
        splash.translatesAutoresizingMaskIntoConstraints = false
        startupView = splash
        content.addSubview(splash)
        content.addSubview(startupError)
        NSLayoutConstraint.activate([
            webView.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            webView.topAnchor.constraint(equalTo: content.topAnchor),
            webView.bottomAnchor.constraint(equalTo: content.bottomAnchor),
            splash.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            splash.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            splash.topAnchor.constraint(equalTo: content.topAnchor),
            splash.bottomAnchor.constraint(equalTo: content.bottomAnchor),
            startupError.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            startupError.centerYAnchor.constraint(equalTo: content.centerYAnchor),
            startupError.widthAnchor.constraint(lessThanOrEqualToConstant: 540)
        ])
        if let page = Bundle.main.url(forResource: "startup", withExtension: "html") {
            splash.loadFileURL(page, allowingReadAccessTo: page)
        }
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1220, height: 800),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "PSD Shelf"
        window.appearance = NSAppearance(named: .aqua)
        window.minSize = NSSize(width: 640, height: 470)
        window.contentView = content
        window.tabbingMode = .disallowed
        window.setFrameAutosaveName("Shelf")
        window.center()
        window.makeKeyAndOrderFront(nil)
    }

    private func startBackend() {
        let executable = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Helpers/psd-shelf-backend.app/Contents/MacOS/psd-shelf-backend")
        let process = Process()
        let stdout = Pipe()
        process.executableURL = executable
        let cache = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("PSD Shelf/Library", isDirectory: true)
        let libraryData = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("PSD Shelf", isDirectory: true)
        process.arguments = ["--port", "0", "--desktop", "--persistent-cache", cache.path,
                             "--library-data", libraryData.path]
        process.standardOutput = stdout
        process.standardError = FileHandle.standardError
        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let bytes = handle.availableData
            DispatchQueue.main.async { self?.receivedStartup(bytes) }
        }
        process.terminationHandler = { [weak self] process in
            DispatchQueue.main.async { self?.backendExited(process.terminationStatus) }
        }
        do {
            try process.run()
            server = process
            output = stdout
        } catch {
            stdout.fileHandleForReading.readabilityHandler = nil
            showFailure("无法启动预览服务。\n\(error.localizedDescription)")
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 15) { [weak self] in
            guard let self, self.serverURL == nil, self.server?.isRunning == true else { return }
            self.showFailure("预览服务启动超时。请退出并重新打开 PSD Shelf。")
            self.server?.terminate()
        }
    }

    private func receivedStartup(_ bytes: Data) {
        guard !bytes.isEmpty, serverURL == nil, startupError.isHidden, !quitting else { return }
        startupData.append(bytes)
        guard let newline = startupData.firstIndex(of: 10) else { return }
        let line = String(decoding: startupData[..<newline], as: UTF8.self)
        startupData.removeAll()
        guard let url = URL(string: line), url.scheme == "http",
              url.host == "127.0.0.1", url.port != nil else {
            showFailure("预览服务返回了无效地址。请退出并重新打开 PSD Shelf。")
            return
        }
        serverURL = url
        webView.load(URLRequest(url: url))
        DispatchQueue.main.asyncAfter(deadline: .now() + 20) { [weak self] in
            guard let self, !self.ready, self.startupError.isHidden, !self.quitting else { return }
            self.showFailure("载入素材库超时。请退出并重新打开 PSD Shelf。")
        }
    }

    private func backendExited(_ status: Int32) {
        output?.fileHandleForReading.readabilityHandler = nil
        output = nil
        server = nil
        if quitting {
            NSApp.reply(toApplicationShouldTerminate: true)
        } else if startupError.isHidden {
            showFailure("预览服务已退出（\(status)）。请退出并重新打开 PSD Shelf。")
        }
    }

    private func showFailure(_ message: String) {
        ready = false
        openItem.isEnabled = false
        webView.isHidden = true
        startupView?.removeFromSuperview()
        startupView = nil
        startupError.stringValue = message
        startupError.isHidden = false
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showNavigationFailure(error)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showNavigationFailure(error)
    }

    private func showNavigationFailure(_ error: Error) {
        guard !quitting, startupError.isHidden else { return }
        showFailure("无法打开本地预览。\n\(error.localizedDescription)")
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url, let serverURL,
              url.scheme == "http", url.host == serverURL.host, url.port == serverURL.port else {
            decisionHandler(.cancel)
            return
        }
        decisionHandler(url.path.hasPrefix("/download/") ? .download : .allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        guard let responseURL = response.url, let serverURL,
              responseURL.host == serverURL.host, responseURL.port == serverURL.port,
              let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            completionHandler(nil)
            showAlert("无法下载参考图", "导出可能已过期，请重新生成。")
            return
        }
        let files = FileManager.default
        let directory = files.temporaryDirectory.appendingPathComponent("psd-shelf-" + UUID().uuidString)
        do {
            try files.createDirectory(at: directory, withIntermediateDirectories: false,
                                      attributes: [.posixPermissions: 0o700])
            let name = (suggestedFilename as NSString).lastPathComponent
            let file = directory.appendingPathComponent(name.isEmpty ? "PSD Shelf 导出" : name)
            downloadFiles[ObjectIdentifier(download)] = file
            completionHandler(file)
        } catch {
            completionHandler(nil)
            showAlert("无法暂存导出文件", error.localizedDescription)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let file = downloadFiles.removeValue(forKey: ObjectIdentifier(download)) else { return }
        let save = NSSavePanel()
        save.nameFieldStringValue = file.lastPathComponent
        save.canCreateDirectories = true
        save.beginSheetModal(for: window) { [weak self] result in
            let files = FileManager.default
            defer { try? files.removeItem(at: file.deletingLastPathComponent()) }
            guard result == .OK, let target = save.url else { return }
            do {
                let scratch = try files.url(for: .itemReplacementDirectory, in: .userDomainMask,
                                            appropriateFor: target, create: true)
                defer { try? files.removeItem(at: scratch) }
                let staged = scratch.appendingPathComponent(target.lastPathComponent)
                try files.copyItem(at: file, to: staged)
                if files.fileExists(atPath: target.path) {
                    _ = try files.replaceItemAt(target, withItemAt: staged)
                } else {
                    try files.moveItem(at: staged, to: target)
                }
            } catch {
                self?.showAlert("无法保存导出文件", error.localizedDescription)
            }
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let file = downloadFiles.removeValue(forKey: ObjectIdentifier(download)) {
            try? FileManager.default.removeItem(at: file.deletingLastPathComponent())
            if !quitting { showAlert("导出下载失败", error.localizedDescription) }
        }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard message.name == "copyReference", message.frameInfo.isMainFrame, ready, !quitting,
              let text = message.body as? String, text.utf8.count <= 24_000_000,
              let data = Data(base64Encoded: text),
              data.starts(with: [137, 80, 78, 71, 13, 10, 26, 10]) else {
            replyHandler(nil, "参考图无效")
            return
        }
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        if pasteboard.setData(data, forType: .png) {
            replyHandler(true, nil)
        } else {
            replyHandler(nil, "无法复制参考图")
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, !quitting else { return }
        if message.name == "shelfStartup", startupError.isHidden {
            if message.body as? String == "ready" {
                ready = true
                openItem.isEnabled = true
                startupView?.removeFromSuperview()
                startupView = nil
                window.makeFirstResponder(webView)
            } else if message.body as? String == "failed" {
                showFailure("无法载入 PSD Shelf。请退出并重新打开应用。")
            }
        } else if message.name == "chooseFolder" {
            chooseFolder()
        } else if message.name == "openInPhotoshop", let path = message.body as? String {
            openInPhotoshop(path)
        }
    }

    private func openInPhotoshop(_ path: String) {
        let file = URL(fileURLWithPath: path).standardizedFileURL
        guard ["psd", "psb"].contains(file.pathExtension.lowercased()),
              FileManager.default.isReadableFile(atPath: file.path) else {
            showAlert("无法打开源文件", "文件已移走或不可读，请先刷新图库。")
            return
        }
        guard let photoshop = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.adobe.Photoshop") else {
            showAlert("找不到 Adobe Photoshop", "安装 Photoshop 后，可以从画板列表直接打开源文件。")
            return
        }
        Task { @MainActor in
            do {
                _ = try await NSWorkspace.shared.open([file], withApplicationAt: photoshop, configuration: .init())
            } catch {
                self.showAlert("Photoshop 未能打开文件", error.localizedDescription)
            }
        }
    }

    private func showAlert(_ title: String, _ information: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = information
        alert.beginSheetModal(for: window, completionHandler: nil)
    }

    @objc private func chooseFolder() {
        guard ready, panel == nil else { return }
        let picker = NSOpenPanel()
        picker.title = "选取 PSD 和 PSB 所在文件夹"
        picker.prompt = "选取"
        picker.canChooseFiles = false
        picker.canChooseDirectories = true
        picker.allowsMultipleSelection = false
        if let lastFolder = UserDefaults.standard.string(forKey: "lastFolder"),
           FileManager.default.fileExists(atPath: lastFolder) {
            picker.directoryURL = URL(fileURLWithPath: lastFolder, isDirectory: true)
        }
        panel = picker
        picker.beginSheetModal(for: window) { [weak self] result in
            guard let self else { return }
            self.panel = nil
            guard result == .OK, let path = picker.url?.path else { return }
            self.scanFolder(path)
        }
    }

    private func scanFolder(_ path: String) {
        UserDefaults.standard.set(path, forKey: "lastFolder")
        Task { @MainActor in
            do {
                _ = try await self.webView.callAsyncJavaScript(
                    "await scan(path)", arguments: ["path": path], in: nil, contentWorld: .page
                )
            } catch {
                self.showAlert("无法打开文件夹", error.localizedDescription)
            }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "chooseFolder")
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "openInPhotoshop")
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "shelfStartup")
        guard let server, server.isRunning else { return .terminateNow }
        quitting = true
        server.terminate()
        return .terminateLater
    }
}
