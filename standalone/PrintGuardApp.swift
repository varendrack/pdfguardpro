import Cocoa
import Darwin
import UniformTypeIdentifiers
import WebKit

final class PrintGuardAppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var engineProcess: Process?
    private var serverPort: Int = 47821
    private var isPageLoaded: Bool = false
    private var pendingPDFPath: String?
    private var isShuttingDown: Bool = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupMainMenu()
        setupWindowAndWebView()
        showSplashScreen()

        serverPort = findAvailablePort(preferred: 47821, fallbackRange: 47822...47840)
        startEngineProcess()
        waitForEngineReady(timeoutSeconds: 25.0)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        isShuttingDown = true
        stopEngineProcess()
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        for url in urls where url.isFileURL {
            if url.pathExtension.lowercased() == "pdf" {
                handleIncomingPDF(path: url.path)
                break
            }
        }
    }

    func application(_ sender: NSApplication, openFile filename: String) -> Bool {
        if filename.lowercased().hasSuffix(".pdf") {
            handleIncomingPDF(path: filename)
            return true
        }
        return false
    }

    // MARK: - Window & WebView Setup

    private func setupWindowAndWebView() {
        let contentRect = NSRect(x: 0, y: 0, width: 1360, height: 880)
        window = NSWindow(
            contentRect: contentRect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "PrintGuard Pro"
        window.minSize = NSSize(width: 1024, height: 680)
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(calibratedRed: 0.05, green: 0.06, blue: 0.08, alpha: 1.0)
        window.center()
        window.setFrameAutosaveName("PrintGuardProStandaloneWindow")
        window.delegate = self

        let contentController = WKUserContentController()
        contentController.add(self, name: "printguardNative")

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")

        webView = WKWebView(frame: contentRect, configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")

        window.contentView = webView
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func showSplashScreen() {
        let html = """
        <!doctype html>
        <html lang="fr">
        <head>
          <meta charset="utf-8" />
          <style>
            html, body {
              margin: 0; padding: 0; width: 100%; height: 100%;
              background: #0d1017; color: #f8fafc;
              font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
              display: flex; align-items: center; justify-content: center;
              user-select: none;
            }
            .card { text-align: center; max-width: 420px; padding: 32px; }
            .badge {
              width: 64px; height: 64px; margin: 0 auto 18px;
              border-radius: 16px;
              background: linear-gradient(135deg, #2563eb, #1e3a8a);
              display: flex; align-items: center; justify-content: center;
              font-weight: 800; font-size: 24px; letter-spacing: 0.5px;
              box-shadow: 0 12px 32px rgba(37, 99, 235, 0.35);
            }
            h1 { font-size: 20px; font-weight: 700; margin: 0 0 8px; }
            p { font-size: 13px; color: #94a3b8; margin: 0 0 22px; }
            .spinner {
              width: 26px; height: 26px; margin: 0 auto;
              border: 3px solid rgba(148, 163, 184, 0.25);
              border-top-color: #60a5fa; border-radius: 50%;
              animation: spin 0.8s linear infinite;
            }
            @keyframes spin { to { transform: rotate(360deg); } }
          </style>
        </head>
        <body>
          <div class="card">
            <div class="badge">PG</div>
            <h1>PrintGuard Pro</h1>
            <p>Démarrage du moteur prépresse autonome…</p>
            <div class="spinner"></div>
          </div>
        </body>
        </html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    private func showStartupError(message: String, logPath: String) {
        let escapedMsg = message
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
        let escapedLog = logPath
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
        let html = """
        <!doctype html>
        <html lang="fr">
        <head>
          <meta charset="utf-8" />
          <style>
            html, body {
              margin: 0; padding: 0; width: 100%; height: 100%;
              background: #0d1017; color: #f8fafc;
              font-family: -apple-system, BlinkMacSystemFont, sans-serif;
              display: flex; align-items: center; justify-content: center;
            }
            .box {
              max-width: 560px; background: #161b26; border: 1px solid #334155;
              border-radius: 14px; padding: 28px;
            }
            h2 { margin: 0 0 10px; color: #fca5a5; font-size: 18px; }
            p { color: #cbd5e1; font-size: 13px; line-height: 1.5; }
            code {
              display: block; margin-top: 12px; padding: 10px;
              background: #0b0f17; border-radius: 8px; color: #93c5fd;
              font-size: 12px; word-break: break-all;
            }
          </style>
        </head>
        <body>
          <div class="box">
            <h2>Impossible de démarrer le moteur PrintGuard Pro</h2>
            <p>\(escapedMsg)</p>
            <p>Consultez le journal technique :</p>
            <code>\(escapedLog)</code>
          </div>
        </body>
        </html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    // MARK: - Embedded Python Engine Lifecycle

    private func appSupportDir() -> URL {
        let fm = FileManager.default
        let base = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        let dir = base.appendingPathComponent("PrintGuardPro", isDirectory: true)
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private func engineLogURL() -> URL {
        return appSupportDir().appendingPathComponent("standalone_engine.log")
    }

    private func findAvailablePort(preferred: Int, fallbackRange: ClosedRange<Int>) -> Int {
        if canBindLocalPort(preferred) {
            return preferred
        }
        for candidate in fallbackRange {
            if canBindLocalPort(candidate) {
                return candidate
            }
        }
        return findEphemeralPort() ?? preferred
    }

    private func canBindLocalPort(_ port: Int) -> Bool {
        let sock = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        guard sock >= 0 else { return false }
        defer { Darwin.close(sock) }

        var reuse: Int32 = 1
        setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &reuse, socklen_t(MemoryLayout<Int32>.size))

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")

        let bound = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(sock, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        return bound == 0
    }

    private func findEphemeralPort() -> Int? {
        let sock = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        guard sock >= 0 else { return nil }
        defer { Darwin.close(sock) }

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = 0
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")

        let bound = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(sock, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bound == 0 else { return nil }

        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        let gotName = withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.getsockname(sock, $0, &len)
            }
        }
        guard gotName == 0 else { return nil }
        return Int(UInt16(bigEndian: addr.sin_port))
    }

    private func startEngineProcess() {
        guard let resourceURL = Bundle.main.resourceURL else {
            showStartupError(message: "Ressources du bundle .app introuvables.", logPath: engineLogURL().path)
            return
        }
        let engineBinary = resourceURL.appendingPathComponent("engine/printguard_engine")
        guard FileManager.default.isExecutableFile(atPath: engineBinary.path) else {
            showStartupError(
                message: "Binaire moteur manquant : \(engineBinary.path)",
                logPath: engineLogURL().path
            )
            return
        }

        let logURL = engineLogURL()
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        let logHandle = try? FileHandle(forWritingTo: logURL)
        if let lh = logHandle {
            _ = try? lh.seekToEnd()
        }

        let proc = Process()
        proc.executableURL = engineBinary
        proc.currentDirectoryURL = engineBinary.deletingLastPathComponent()

        var env = ProcessInfo.processInfo.environment
        env["PRINTGUARD_PORT"] = String(serverPort)
        env["PRINTGUARD_STANDALONE"] = "1"
        env["PRINTGUARD_PARENT_PID"] = String(ProcessInfo.processInfo.processIdentifier)
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env

        if let lh = logHandle {
            proc.standardOutput = lh
            proc.standardError = lh
        }

        proc.terminationHandler = { [weak self] terminated in
            DispatchQueue.main.async {
                guard let self = self, !self.isShuttingDown else { return }
                if !self.isPageLoaded {
                    self.showStartupError(
                        message: "Le moteur s'est arrêté de manière inattendue (code \(terminated.terminationStatus)).",
                        logPath: logURL.path
                    )
                }
            }
        }

        do {
            try proc.run()
            engineProcess = proc
        } catch {
            showStartupError(message: error.localizedDescription, logPath: logURL.path)
        }
    }

    private func stopEngineProcess() {
        guard let proc = engineProcess else { return }
        if proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(2.0)
            while proc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
        }
        engineProcess = nil
    }

    private func waitForEngineReady(timeoutSeconds: TimeInterval) {
        let deadline = Date().addingTimeInterval(timeoutSeconds)
        let healthURL = URL(string: "http://127.0.0.1:\(serverPort)/api/health")!

        func probe() {
            if isShuttingDown { return }
            if let proc = engineProcess, !proc.isRunning {
                return
            }
            var req = URLRequest(url: healthURL)
            req.timeoutInterval = 1.0
            URLSession.shared.dataTask(with: req) { [weak self] data, response, _ in
                guard let self = self else { return }
                if let http = response as? HTTPURLResponse, http.statusCode == 200, data != nil {
                    DispatchQueue.main.async {
                        self.loadStudio()
                    }
                    return
                }
                if Date() < deadline {
                    DispatchQueue.global().asyncAfter(deadline: .now() + 0.15) {
                        probe()
                    }
                } else {
                    DispatchQueue.main.async {
                        self.showStartupError(
                            message: "Délai d'attente dépassé sur http://127.0.0.1:\(self.serverPort).",
                            logPath: self.engineLogURL().path
                        )
                    }
                }
            }.resume()
        }

        DispatchQueue.global().async {
            probe()
        }
    }

    private func loadStudio() {
        guard let url = URL(string: "http://127.0.0.1:\(serverPort)/") else { return }
        webView.load(URLRequest(url: url))
    }

    // MARK: - PDF Opening & Native Bridge

    private func handleIncomingPDF(path: String) {
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if !isPageLoaded {
            pendingPDFPath = path
            return
        }
        injectExternalPDF(path: path)
    }

    private func injectExternalPDF(path: String) {
        guard let jsonData = try? JSONSerialization.data(withJSONObject: [path]),
              let jsonArray = String(data: jsonData, encoding: .utf8) else { return }
        let arg = String(jsonArray.dropFirst().dropLast())
        let js = "if (window.printguardHandleExternalPdf) { window.printguardHandleExternalPdf(\(arg)); }"
        webView.evaluateJavaScript(js, completionHandler: nil)
    }

    private func presentOpenPDFPanel() {
        let panel = NSOpenPanel()
        panel.title = "Sélectionnez un fichier PDF à contrôler"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.pdf]

        panel.beginSheetModal(for: window) { [weak self] response in
            guard let self = self, response == .OK, let url = panel.url else { return }
            self.handleIncomingPDF(path: url.path)
        }
    }

    // MARK: - WKScriptMessageHandler

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "printguardNative",
              let body = message.body as? [String: Any],
              let action = body["action"] as? String else { return }
        if action == "browsePdf" {
            presentOpenPDFPanel()
        }
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard let url = webView.url, url.host == "127.0.0.1" else { return }
        isPageLoaded = true
        if let pending = pendingPDFPath {
            pendingPDFPath = nil
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
                self?.injectExternalPDF(path: pending)
            }
        }
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        if let url = navigationAction.request.url {
            let scheme = (url.scheme ?? "").lowercased()
            let host = (url.host ?? "").lowercased()
            if (scheme == "http" || scheme == "https") && host != "127.0.0.1" && host != "localhost" {
                NSWorkspace.shared.open(url)
                decisionHandler(.cancel)
                return
            }
        }
        decisionHandler(.allow)
    }

    // MARK: - WKUIDelegate (Alert, Confirm, File Upload Panel)

    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping () -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = "PrintGuard Pro"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window) { _ in
            completionHandler()
        }
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (Bool) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = "PrintGuard Pro"
        alert.informativeText = message
        alert.addButton(withTitle: "Confirmer")
        alert.addButton(withTitle: "Annuler")
        alert.beginSheetModal(for: window) { resp in
            completionHandler(resp == .alertFirstButtonReturn)
        }
    }

    func webView(
        _ webView: WKWebView,
        runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping ([URL]?) -> Void
    ) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.allowedContentTypes = [.pdf]
        panel.beginSheetModal(for: window) { resp in
            if resp == .OK {
                completionHandler(panel.urls)
            } else {
                completionHandler(nil)
            }
        }
    }

    // MARK: - macOS Menu Bar

    private func triggerWebAction(_ action: String) {
        let js = "if (window.printguardTriggerMenuAction) { window.printguardTriggerMenuAction('\(action)'); }"
        webView?.evaluateJavaScript(js, completionHandler: nil)
    }

    @objc private func menuOpenPDF(_ sender: Any?) { presentOpenPDFPanel() }
    @objc private func menuCheckUpdates(_ sender: Any?) { triggerWebAction("checkUpdates") }
    @objc private func menuLockApp(_ sender: Any?) { triggerWebAction("lockApp") }
    @objc private func menuOpenDepot(_ sender: Any?) { triggerWebAction("openDepot") }
    @objc private func menuOpenSortie(_ sender: Any?) { triggerWebAction("openSortie") }
    @objc private func menuSetupDesktop(_ sender: Any?) { triggerWebAction("setupHotfolderDesktop") }
    @objc private func menuReloadStudio(_ sender: Any?) { webView?.reload() }
    @objc private func menuZoomIn(_ sender: Any?) { triggerWebAction("zoomIn") }
    @objc private func menuZoomOut(_ sender: Any?) { triggerWebAction("zoomOut") }
    @objc private func menuZoomFit(_ sender: Any?) { triggerWebAction("zoomFit") }

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // App menu
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "PrintGuard Pro")
        appMenu.addItem(withTitle: "À propos de PrintGuard Pro", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Vérifier les mises à jour…", action: #selector(menuCheckUpdates(_:)), keyEquivalent: "")
        appMenu.addItem(withTitle: "Verrouiller ce Mac…", action: #selector(menuLockApp(_:)), keyEquivalent: "l")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Masquer PrintGuard Pro", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = NSMenuItem(title: "Masquer les autres", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(withTitle: "Tout afficher", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Quitter PrintGuard Pro", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        // File menu
        let fileItem = NSMenuItem()
        let fileMenu = NSMenu(title: "Fichier")
        fileMenu.addItem(withTitle: "Ouvrir un PDF…", action: #selector(menuOpenPDF(_:)), keyEquivalent: "o")
        fileMenu.addItem(NSMenuItem.separator())
        fileMenu.addItem(withTitle: "Ouvrir dossier Dépôt", action: #selector(menuOpenDepot(_:)), keyEquivalent: "")
        fileMenu.addItem(withTitle: "Ouvrir dossier Sortie", action: #selector(menuOpenSortie(_:)), keyEquivalent: "")
        fileMenu.addItem(withTitle: "Créer les icônes Hotfolder sur le Bureau", action: #selector(menuSetupDesktop(_:)), keyEquivalent: "")
        fileMenu.addItem(NSMenuItem.separator())
        fileMenu.addItem(withTitle: "Fermer la fenêtre", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        fileItem.submenu = fileMenu
        mainMenu.addItem(fileItem)

        // Edit menu (enables Cmd+C/V/X/A/Z inside WKWebView)
        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "Édition")
        editMenu.addItem(withTitle: "Annuler", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Rétablir", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "Couper", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copier", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Coller", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Tout sélectionner", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        mainMenu.addItem(editItem)

        // View menu
        let viewItem = NSMenuItem()
        let viewMenu = NSMenu(title: "Affichage")
        viewMenu.addItem(withTitle: "Recharger Studio", action: #selector(menuReloadStudio(_:)), keyEquivalent: "r")
        viewMenu.addItem(NSMenuItem.separator())
        viewMenu.addItem(withTitle: "Zoom avant", action: #selector(menuZoomIn(_:)), keyEquivalent: "+")
        viewMenu.addItem(withTitle: "Zoom arrière", action: #selector(menuZoomOut(_:)), keyEquivalent: "-")
        viewMenu.addItem(withTitle: "Ajuster à la fenêtre", action: #selector(menuZoomFit(_:)), keyEquivalent: "0")
        viewItem.submenu = viewMenu
        mainMenu.addItem(viewItem)

        // Window menu
        let winItem = NSMenuItem()
        let winMenu = NSMenu(title: "Fenêtre")
        winMenu.addItem(withTitle: "Réduire", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: "Agrandir / Réduire", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        winItem.submenu = winMenu
        mainMenu.addItem(winItem)

        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = winMenu
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = PrintGuardAppDelegate()
app.delegate = delegate
app.run()
