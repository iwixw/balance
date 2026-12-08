package ru.balance.mobile;

import android.app.Activity;
import android.net.Uri;
import android.os.Bundle;
import android.util.Log;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.TextView;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;

public final class MainActivity extends Activity {
    private static final ExecutorService STARTUP = Executors.newSingleThreadExecutor();
    private WebView webView;
    private static String origin;
    private static String session;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        showMessage("Открываем «Баланс»…");
        STARTUP.execute(() -> {
            try {
                if (origin == null) {
                    File folder = new File(getFilesDir(), "web");
                    copyAssets(folder);
                    if (!Python.isStarted()) {
                        Python.start(new AndroidPlatform(getApplicationContext()));
                    }
                    PyObject runtime = Python.getInstance().getModule("mobile_runtime");
                    String serverUrl = runtime.callAttr(
                        "start", getFilesDir().getAbsolutePath(), folder.getAbsolutePath()
                    ).toString();
                    session = runtime.callAttr("authentication").toString();
                    origin = serverUrl;
                }
                runOnUiThread(() -> showApp(savedInstanceState));
            } catch (Exception error) {
                Log.e("Balance", "Python startup failed", error);
                runOnUiThread(() -> showMessage("Не удалось открыть «Баланс». Попробуйте перезапустить приложение."));
            }
        });
    }

    private void copyAssets(File folder) throws IOException {
        File staticDirectory = new File(folder, "static");
        if (!staticDirectory.isDirectory() && !staticDirectory.mkdirs()) {
            throw new IOException("Cannot create asset directory");
        }
        byte[] buffer = new byte[8192];
        for (String name : getAssets().list("balance")) {
            try (InputStream input = getAssets().open("balance/" + name);
                 FileOutputStream output = new FileOutputStream(new File(staticDirectory, name))) {
                int count;
                while ((count = input.read(buffer)) != -1) {
                    output.write(buffer, 0, count);
                }
            }
        }
    }

    private void showMessage(String message) {
        if (isDestroyed() || isFinishing()) return;
        TextView text = new TextView(this);
        text.setText(message);
        text.setTextSize(18);
        text.setGravity(android.view.Gravity.CENTER);
        text.setPadding(24, 24, 24, 24);
        setContentView(text);
    }

    private void showApp(Bundle state) {
        if (isDestroyed() || isFinishing()) return;
        WebView view = new WebView(this);
        webView = view;
        view.getSettings().setJavaScriptEnabled(true);
        view.getSettings().setDomStorageEnabled(true);
        view.getSettings().setAllowFileAccess(false);
        view.getSettings().setAllowContentAccess(false);
        view.getSettings().setTextZoom(100);
        view.addJavascriptInterface(new KeyboardControl(view), "BalanceKeyboard");
        Uri local = Uri.parse(origin);
        view.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView unused, WebResourceRequest request) {
                Uri target = request.getUrl();
                return !local.getScheme().equals(target.getScheme())
                    || !local.getHost().equals(target.getHost())
                    || local.getPort() != target.getPort();
            }
        });
        setContentView(view);
        CookieManager.getInstance().setCookie(
            origin, "balance_session=" + session + "; Path=/; HttpOnly; SameSite=Strict",
            accepted -> {
                if (isDestroyed() || isFinishing()) return;
                if (!accepted) {
                    showMessage("Не удалось открыть локальное хранилище приложения.");
                } else if (state == null || !origin.equals(state.getString("origin")) || view.restoreState(state) == null) {
                    view.loadUrl(origin + "/");
                }
            }
        );
    }

    public static final class KeyboardControl {
        private final WebView view;

        KeyboardControl(WebView view) {
            this.view = view;
        }

        @JavascriptInterface
        public void show() {
            view.post(() -> {
                if (!view.isAttachedToWindow() || !view.hasWindowFocus()) return;
                InputMethodManager input = view.getContext().getSystemService(InputMethodManager.class);
                if (input != null && view.requestFocus()) {
                    input.showSoftInput(view, InputMethodManager.SHOW_IMPLICIT);
                }
            });
        }

        @JavascriptInterface
        public void hide() {
            view.post(() -> {
                if (!view.isAttachedToWindow()) return;
                InputMethodManager input = view.getContext().getSystemService(InputMethodManager.class);
                if (input != null) {
                    input.hideSoftInputFromWindow(view.getWindowToken(), 0);
                }
            });
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) webView.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        if (webView != null) {
            state.putString("origin", origin);
            webView.saveState(state);
        }
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            setContentView(new TextView(this));
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }
}
