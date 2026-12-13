import Capacitor
import WebKit

/// Keeps the Kioku server's pages inside the app.
///
/// The app's own page (`www/`) checks the server the person chose and calls
/// `allowServer` before opening it. From then on, navigations to that server
/// stay in the web view, and links to anywhere else (a link inside a card,
/// say) open in Safari, as Capacitor does for every outside address.
@objc(KiokuShellPlugin)
public class KiokuShellPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "KiokuShellPlugin"
    public let jsName = "KiokuShell"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "allowServer", returnType: CAPPluginReturnPromise)
    ]

    /// The server's host and port. Only read and written on the main thread.
    private var server: (host: String, port: Int?)?

    @objc func allowServer(_ call: CAPPluginCall) {
        guard let text = call.getString("url"),
              let url = URL(string: text),
              let scheme = url.scheme?.lowercased(), scheme == "https" || scheme == "http",
              let host = url.host?.lowercased() else {
            call.reject("Not a web address.")
            return
        }
        DispatchQueue.main.async {
            self.server = (host, url.port)
            call.resolve()
        }
    }

    override public func shouldOverrideLoad(_ navigationAction: WKNavigationAction) -> NSNumber? {
        guard let server = server,
              let url = navigationAction.request.url,
              let scheme = url.scheme?.lowercased(), scheme == "https" || scheme == "http",
              url.host?.lowercased() == server.host, url.port == server.port else {
            return nil // Capacitor decides, as it would without this plugin
        }
        return false // load it here
    }
}

/// The app's web view: Capacitor's, with the plugin above and swiping back
/// and forward through the pages, as in Safari.
class KiokuViewController: CAPBridgeViewController {
    /// The page background (`--bg`) in the light and dark themes.
    private static let paper = UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 0x1c / 255, green: 0x1b / 255, blue: 0x18 / 255, alpha: 1)
            : UIColor(red: 0xf7 / 255, green: 0xf4 / 255, blue: 0xee / 255, alpha: 1)
    }

    override func capacitorDidLoad() {
        bridge?.registerPluginInstance(KiokuShellPlugin())
        guard let webView = webView else { return }
        webView.allowsBackForwardNavigationGestures = true

        // Behind the page (while it loads, or when it is pulled past its
        // edges), show the paper colour of the phone's light or dark mode
        // rather than always the light one.
        view.backgroundColor = Self.paper
        webView.backgroundColor = Self.paper
        webView.scrollView.backgroundColor = Self.paper

        // The page draws its own top bar under the status bar. From iOS 26 a
        // scroll view also lays a fading tint over that area, and over a web
        // view the tint is mixed from the wrong colour: a grey band in dark
        // mode. The top bar already keeps the status bar readable, so turn
        // the tint off.
        if #available(iOS 26.0, *) {
            webView.scrollView.topEdgeEffect.isHidden = true
        }
    }
}
