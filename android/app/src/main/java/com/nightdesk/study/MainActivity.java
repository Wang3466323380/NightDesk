package com.nightdesk.study;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.util.Base64;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.JsResult;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;

public class MainActivity extends Activity {
    private static final String DEFAULT_URL = "http://43.142.30.211:8080";
    private static final String PREFS_NAME = "nightdesk_prefs";
    private static final String KEY_SERVER_URL = "server_url";

    private WebView webView;
    private long lastBackPress = 0L;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#070B17"));
        setContentView(webView);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);

        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true);

        webView.addJavascriptInterface(new AndroidBridge(this), "NightDeskAndroid");

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onJsAlert(WebView view, String url, String message, JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("夜航自习室")
                        .setMessage(message)
                        .setPositiveButton("确定", (d, w) -> result.confirm())
                        .setOnCancelListener(d -> result.cancel())
                        .show();
                return true;
            }

            @Override
            public boolean onJsConfirm(WebView view, String url, String message, JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("请确认")
                        .setMessage(message)
                        .setPositiveButton("确定", (d, w) -> result.confirm())
                        .setNegativeButton("取消", (d, w) -> result.cancel())
                        .setOnCancelListener(d -> result.cancel())
                        .show();
                return true;
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String targetHost = Uri.parse(getServerUrl()).getHost();
                if (uri.getHost() != null && uri.getHost().equals(targetHost)) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                    return true;
                } catch (Exception ignored) {
                    return false;
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showOfflinePage();
                }
            }
        });

        webView.loadUrl(resolveCanonicalStartUrl(getIntent()));
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (webView != null) {
            webView.loadUrl(resolveCanonicalStartUrl(intent));
        }
    }

    private String resolveCanonicalStartUrl(Intent intent) {
        String base = getServerUrl().replaceAll("/+$", "");
        Uri incoming = intent != null ? intent.getData() : null;
        if (incoming != null) {
            String roomId = incoming.getQueryParameter("room");
            if (roomId != null && roomId.matches("^[A-Za-z0-9_-]{2,40}$")) {
                return base + "/?room=" + Uri.encode(roomId);
            }
        }
        return base;
    }

    private String getServerUrl() {
        SharedPreferences sp = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        return sp.getString(KEY_SERVER_URL, DEFAULT_URL);
    }

    private void showOfflinePage() {
        String current = getServerUrl();
        String html = "<!DOCTYPE html><html><head><meta charset='utf-8'/>"
                + "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
                + "<style>body{margin:0;background:#070B17;color:#F1F5F9;font-family:sans-serif;"
                + "display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:100vh;padding:24px;text-align:center;}"
                + ".card{background:#11182E;border:1px solid rgba(129,140,248,0.35);border-radius:18px;padding:24px;max-width:360px;width:100%;}"
                + "button{margin-top:12px;width:100%;padding:12px;border:none;border-radius:10px;font-size:15px;font-weight:700;cursor:pointer;}"
                + ".primary{background:#6366F1;color:#fff;} .ghost{background:#1E293B;color:#CBD5E1;}</style></head><body>"
                + "<div class='card'><div style='font-size:40px;'>🌙</div><h3>暂时连不上自习室</h3>"
                + "<p style='color:#94A3B8;font-size:13px;line-height:1.6;'>请检查手机网络或关闭代理后重试。<br/>当前地址：" + current + "</p>"
                + "<button class='primary' onclick='NightDeskAndroid.reloadServer()'>🔄 重新连接</button>"
                + "<button class='ghost' onclick='NightDeskAndroid.editServerUrl()'>⚙️ 修改服务器地址</button>"
                + "</div></body></html>";
        webView.loadDataWithBaseURL(null, html, "text/html", "UTF-8", null);
    }

    @Override
    public void onBackPressed() {
        if (webView.canGoBack()) {
            webView.goBack();
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastBackPress < 2000) {
            super.onBackPressed();
        } else {
            lastBackPress = now;
            Toast.makeText(this, "再按一次返回退出夜航自习室", Toast.LENGTH_SHORT).show();
        }
    }

    private class AndroidBridge {
        private final Context ctx;

        AndroidBridge(Context ctx) {
            this.ctx = ctx;
        }

        @JavascriptInterface
        public void reloadServer() {
            runOnUiThread(() -> webView.loadUrl(getServerUrl()));
        }

        @JavascriptInterface
        public void editServerUrl() {
            runOnUiThread(() -> {
                EditText input = new EditText(MainActivity.this);
                input.setText(getServerUrl());
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("设置服务器地址")
                        .setView(input)
                        .setPositiveButton("保存并连接", (d, w) -> {
                            String url = input.getText().toString().trim();
                            if (!url.startsWith("http://") && !url.startsWith("https://")) {
                                url = "http://" + url;
                            }
                            getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                                    .edit()
                                    .putString(KEY_SERVER_URL, url)
                                    .apply();
                            webView.loadUrl(url);
                        })
                        .setNegativeButton("取消", null)
                        .show();
            });
        }

        @JavascriptInterface
        public void savePng(String filename, String dataUrl) {
            // Security: verify caller is trusted NightDesk origin and validate PNG format & size (< 2 MB)
            final String[] currentUrl = {null};
            final java.util.concurrent.CountDownLatch latch = new java.util.concurrent.CountDownLatch(1);
            runOnUiThread(() -> {
                currentUrl[0] = webView != null ? webView.getUrl() : null;
                latch.countDown();
            });
            try { latch.await(1, java.util.concurrent.TimeUnit.SECONDS); } catch (InterruptedException ignored) {}

            String trustedHost = Uri.parse(getServerUrl()).getHost();
            String actualHost = currentUrl[0] != null ? Uri.parse(currentUrl[0]).getHost() : null;
            if (trustedHost == null || !trustedHost.equals(actualHost)) {
                runOnUiThread(() -> Toast.makeText(ctx, "仅允许受信任页面保存画作", Toast.LENGTH_SHORT).show());
                return;
            }
            if (dataUrl == null || !dataUrl.startsWith("data:image/png;base64,") || dataUrl.length() > 3_000_000) {
                runOnUiThread(() -> Toast.makeText(ctx, "图片格式或大小不符合要求", Toast.LENGTH_SHORT).show());
                return;
            }
            try {
                String b64 = dataUrl.substring("data:image/png;base64,".length());
                byte[] bytes = Base64.decode(b64, Base64.DEFAULT);
                // Verify PNG magic signature: 89 50 4E 47 0D 0A 1A 0A
                if (bytes.length < 24 || bytes.length > 2_000_000
                        || (bytes[0] & 0xFF) != 0x89 || bytes[1] != 0x50 || bytes[2] != 0x4E || bytes[3] != 0x47) {
                    runOnUiThread(() -> Toast.makeText(ctx, "无效的 PNG 文件", Toast.LENGTH_SHORT).show());
                    return;
                }
                String safeName = (filename == null || filename.isEmpty())
                        ? "nightdesk-pixel.png"
                        : filename.replaceAll("[^A-Za-z0-9_\\u4e00-\\u9fa5.-]", "_");
                if (!safeName.endsWith(".png")) safeName += ".png";

                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentValues values = new ContentValues();
                    values.put(MediaStore.Images.Media.DISPLAY_NAME, safeName);
                    values.put(MediaStore.Images.Media.MIME_TYPE, "image/png");
                    values.put(MediaStore.Images.Media.RELATIVE_PATH, Environment.DIRECTORY_PICTURES + "/NightDesk");
                    Uri uri = ctx.getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values);
                    if (uri != null) {
                        try (OutputStream os = ctx.getContentResolver().openOutputStream(uri)) {
                            if (os != null) os.write(bytes);
                        }
                    }
                } else {
                    File dir = ctx.getExternalFilesDir(Environment.DIRECTORY_PICTURES);
                    if (dir != null) {
                        File out = new File(dir, safeName);
                        try (FileOutputStream fos = new FileOutputStream(out)) {
                            fos.write(bytes);
                        }
                    }
                }
                runOnUiThread(() -> Toast.makeText(ctx, "📸 像素画作已保存到相册 Pictures/NightDesk！", Toast.LENGTH_LONG).show());
            } catch (Exception e) {
                runOnUiThread(() -> Toast.makeText(ctx, "保存失败：" + e.getMessage(), Toast.LENGTH_SHORT).show());
            }
        }
    }
}
