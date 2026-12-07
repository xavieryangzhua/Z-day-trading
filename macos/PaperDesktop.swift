import Cocoa

// A small native control window. Execution stays in the LaunchAgent / Paper worker.
final class PaperApp: NSObject, NSApplicationDelegate {
    var window: NSWindow!
    var statusLabel = NSTextField(wrappingLabelWithString: "正在读取后台状态…")
    var busy = false
    let root = Bundle.main.object(forInfoDictionaryKey: "ZDayProjectRoot") as! String
    var timer: Timer?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        let menu = NSMenu()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "退出窗口（后台继续）", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let item = NSMenuItem(); item.submenu = appMenu; menu.addItem(item); NSApp.mainMenu = menu
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 630, height: 570),
                          styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        window.title = "Z-Day Paper"
        window.backgroundColor = .white
        let stack = NSStackView(); stack.orientation = .vertical; stack.alignment = .leading; stack.spacing = 18
        stack.translatesAutoresizingMaskIntoConstraints = false
        window.contentView!.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: window.contentView!.leadingAnchor, constant: 26),
            stack.trailingAnchor.constraint(equalTo: window.contentView!.trailingAnchor, constant: -26),
            stack.topAnchor.constraint(equalTo: window.contentView!.topAnchor, constant: 26)])
        let heading = NSTextField(labelWithString: "Paper 自动交易")
        heading.font = .boldSystemFont(ofSize: 24); stack.addArrangedSubview(heading)
        statusLabel.font = .systemFont(ofSize: 14)
        statusLabel.textColor = .black
        statusLabel.widthAnchor.constraint(equalToConstant: 575).isActive = true
        statusLabel.heightAnchor.constraint(greaterThanOrEqualToConstant: 90).isActive = true
        stack.addArrangedSubview(statusLabel)
        let detail = NSTextField(wrappingLabelWithString:
            "纽约时间 09:15 打开 Gateway · 09:25 准备策略 · 09:30 起交易\n收盘前 1 分钟清仓；节假日休息，半日市提前结束。\n首次本金在 Paper 页面设置，逐日累计净盈亏；低于 $2,000 停开仓。")
        detail.textColor = .darkGray; detail.font = .systemFont(ofSize: 13)
        stack.addArrangedSubview(detail)
        let row1 = NSStackView(); row1.spacing = 10
        row1.addArrangedSubview(button("交易页面与逐笔日志", #selector(dashboard)))
        row1.addArrangedSubview(button("打开 Gateway", #selector(gateway)))
        stack.addArrangedSubview(row1)
        let row2 = NSStackView(); row2.spacing = 10
        row2.addArrangedSubview(button("启用 / 更新默认参数", #selector(enable)))
        row2.addArrangedSubview(button("暂停后续自动启动", #selector(pause)))
        stack.addArrangedSubview(row2)
        let row3 = NSStackView(); row3.spacing = 10
        row3.addArrangedSubview(button("恢复后台服务（保持暂停）", #selector(restoreService)))
        row3.addArrangedSubview(button("异常交易手动恢复", #selector(dashboard)))
        stack.addArrangedSubview(row3)
        stack.addArrangedSubview(button("设置工作日唤醒（需Mac管理员验证）", #selector(wake)))
        let note = NSTextField(wrappingLabelWithString:
            "后台离线时，先暂停并恢复后台服务，再按需启用计划。异常交易恢复请在网页顶部核对后操作。\n关闭窗口不停止后台；暂停不立即平仓。请保持登录、供电及联网；锁屏/关显示器可运行，真正休眠/断电不能交易。Gateway 重认证须手动完成。")
        note.font = .systemFont(ofSize: 12); note.textColor = .darkGray; stack.addArrangedSubview(note)
        window.center(); window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true)
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in self?.refresh() }
    }

    func button(_ text: String, _ action: Selector) -> NSButton {
        let b = NSButton(title: text, target: self, action: action); b.bezelStyle = .rounded; return b
    }
    func run(_ action: String, completion: @escaping (String, Int32) -> Void) {
        DispatchQueue.global(qos: .utility).async {
            let p = Process(); let out = Pipe()
            p.executableURL = URL(fileURLWithPath: self.root + "/.venv/bin/python")
            p.arguments = [self.root + "/paper_schedule.py", action]
            p.currentDirectoryURL = URL(fileURLWithPath: self.root)
            p.standardOutput = out; p.standardError = out
            do {
                try p.run()
                let bytes = out.fileHandleForReading.readDataToEndOfFile(); p.waitUntilExit()
                let result = String(data: bytes, encoding: .utf8) ?? "无法读取状态"
                DispatchQueue.main.async { completion(result, p.terminationStatus) }
            } catch { DispatchQueue.main.async { completion(error.localizedDescription, 1) } }
        }
    }
    func refresh() {
        if busy { return }; busy = true
        run("status") { text, code in
            self.busy = false
            if code == 0, let data = text.data(using: .utf8),
               let result = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                let enabled = result["enabled"] as? Bool == true
                let message = result["message"] as? String ?? ""
                let updated = result["updated_at"] as? String ?? "暂无心跳"
                self.statusLabel.stringValue = "\(enabled ? "每日自动启动：已启用" : "每日自动启动：已暂停")\n\(message)\n后台心跳：\(updated)"
            } else { self.statusLabel.stringValue = text }
        }
    }
    func command(_ action: String) {
        run(action) { text, code in
            if code != 0 { let alert = NSAlert(); alert.messageText = "操作未完成"; alert.informativeText = text; alert.runModal() }
            self.refresh()
        }
    }
    @objc func dashboard() { command("dashboard") }
    @objc func gateway() { command("gateway") }
    @objc func pause() { command("pause") }
    @objc func restoreService() { command("restore-service") }
    @objc func wake() { command("wake") }
    @objc func enable() {
        let alert = NSAlert()
        alert.messageText = "启用每日 Paper 自动交易"
        alert.informativeText = "载入已保存的 Paper 默认参数和首次本金，用于下次自动启动。连续账户首次启动后本金锁定，累计盈亏不重置；本金不同则拒绝更新。09:25–09:35 内可自动启动今天的模拟交易，其余时间等待下个交易日。"
        alert.addButton(withTitle: "启用"); alert.addButton(withTitle: "取消")
        if alert.runModal() == .alertFirstButtonReturn { command("enable") }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}
let delegate = PaperApp()
NSApplication.shared.delegate = delegate
NSApplication.shared.run()
