package com.tripwise.app;

import android.content.Intent;
import android.net.Uri;
import android.webkit.WebView;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {

    private static final String OAUTH_SCHEME = "tripwise";
    private static final String OAUTH_HOST = "auth";
    private static final String OAUTH_CALLBACK_PREFIX = "/callback";
    private static final String WEBVIEW_LOGIN_PATH = "/src/screens/auth/login.html";

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleOAuthDeepLinkIntent(intent);
    }

    private void handleOAuthDeepLinkIntent(Intent intent) {
        if (intent == null || this.bridge == null) {
            return;
        }
        if (!Intent.ACTION_VIEW.equals(intent.getAction())) {
            return;
        }

        Uri data = intent.getData();
        if (!isOAuthCallbackUri(data)) {
            return;
        }

        String encodedQuery = data.getEncodedQuery();
        String encodedFragment = data.getEncodedFragment();
        // Consume the deep-link URI once so configuration changes never replay PKCE codes.
        intent.setData(null);

        String effectiveQuery = "";
        if (encodedQuery != null && !encodedQuery.isEmpty()) {
            effectiveQuery = encodedQuery;
        } else if (encodedFragment != null && !encodedFragment.isEmpty()) {
            effectiveQuery = encodedFragment;
        }

        WebView webView = this.bridge.getWebView();
        if (webView == null) {
            return;
        }

        String baseOrigin = resolveLocalWebOrigin();
        final String targetUrl =
            baseOrigin + WEBVIEW_LOGIN_PATH + (effectiveQuery.isEmpty() ? "" : "?" + effectiveQuery);

        webView.post(() -> webView.loadUrl(targetUrl));
    }

    private boolean isOAuthCallbackUri(Uri uri) {
        if (uri == null) {
            return false;
        }
        String scheme = uri.getScheme();
        String host = uri.getHost();
        String path = uri.getPath();
        if (!OAUTH_SCHEME.equalsIgnoreCase(scheme) || !OAUTH_HOST.equalsIgnoreCase(host)) {
            return false;
        }
        return path != null && (OAUTH_CALLBACK_PREFIX.equals(path) || path.startsWith(OAUTH_CALLBACK_PREFIX + "/"));
    }

    private String resolveLocalWebOrigin() {
        String serverUrl = this.bridge.getServerUrl();
        if (serverUrl != null && !serverUrl.trim().isEmpty()) {
            String trimmed = serverUrl.trim();
            return trimmed.endsWith("/") ? trimmed.substring(0, trimmed.length() - 1) : trimmed;
        }
        String scheme = this.bridge.getScheme() != null ? this.bridge.getScheme() : "https";
        String host = this.bridge.getHost() != null ? this.bridge.getHost() : "localhost";
        return scheme + "://" + host;
    }
}
