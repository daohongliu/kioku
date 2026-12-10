package io.github.daohongliu.kioku;

import android.net.Uri;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.util.Locale;

/**
 * Keeps the Kioku server's pages inside the app.
 *
 * The app's own page (www/) checks the server the person chose and calls
 * allowServer before opening it. From then on, navigations to that server
 * stay in the web view, and links to anywhere else (a link inside a card,
 * say) open in the browser, as Capacitor does for every outside address.
 */
@CapacitorPlugin(name = "KiokuShell")
public class KiokuShellPlugin extends Plugin {

    private volatile String host;
    private volatile int port = -1;

    @PluginMethod
    public void allowServer(PluginCall call) {
        String text = call.getString("url");
        Uri uri = text == null ? null : Uri.parse(text);
        if (uri == null || uri.getHost() == null || !isWeb(uri)) {
            call.reject("Not a web address.");
            return;
        }
        port = uri.getPort();
        host = uri.getHost().toLowerCase(Locale.ROOT);
        call.resolve();
    }

    @Override
    public Boolean shouldOverrideLoad(Uri url) {
        String allowed = host;
        if (allowed == null || url.getHost() == null || !isWeb(url)) return null;
        if (allowed.equals(url.getHost().toLowerCase(Locale.ROOT)) && url.getPort() == port) {
            return false; // load it here
        }
        return null; // Capacitor decides, as it would without this plugin
    }

    private static boolean isWeb(Uri uri) {
        String scheme = uri.getScheme();
        return "https".equalsIgnoreCase(scheme) || "http".equalsIgnoreCase(scheme);
    }
}
