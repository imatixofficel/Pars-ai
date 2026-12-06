"""Turns model-written files into a buildable Android project (or a plain ZIP), and optionally builds the APK."""
import io, os, re, shutil, subprocess, tempfile, threading, zipfile
from pathlib import Path

HERE = Path(__file__).parent
PKG_DIR = "app/src/main/java/com/parsai/app/"
MAX_FILES, MAX_BYTES = 80, 2_000_000
SEG = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")


class Bad(Exception):
    pass


class Busy(Exception):
    pass


class BuildError(Exception):
    pass


def clean_name(name):
    name = re.sub(r"[^\w \-.]", "", str(name or ""), flags=re.UNICODE).strip()[:40]
    return name or "Pars App"


def clean_files(files, native=False):
    if not isinstance(files, list) or not files or len(files) > MAX_FILES:
        raise Bad("bad_files")
    out, total = {}, 0
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("path"), str) or not isinstance(f.get("content"), str):
            raise Bad("bad_files")
        path = f["path"].strip()
        if path.startswith("./"):
            path = path[2:]
        segs = path.split("/")
        if not path or len(path) > 200 or any(s in (".", "..") or not SEG.match(s) for s in segs):
            raise Bad("bad_path")
        if native and not path.startswith("app/src/main/"):
            raise Bad("bad_path")  # models may never replace build scripts
        total += len(f["content"].encode())
        out[path] = f["content"]
    if total > MAX_BYTES:
        raise Bad("too_big")
    return out


def _scaffold(name):
    ic192 = (HERE / "scaffold_assets/ic_192.png").read_bytes()
    ic96 = (HERE / "scaffold_assets/ic_96.png").read_bytes()
    return {
        "settings.gradle": """pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories { google(); mavenCentral() }
}
rootProject.name = "ParsApp"
include(":app")
""",
        "build.gradle": """plugins {
    id 'com.android.application' version '8.5.2' apply false
    id 'org.jetbrains.kotlin.android' version '1.9.24' apply false
}
""",
        "gradle.properties": "org.gradle.jvmargs=-Xmx2g -Dfile.encoding=UTF-8\nandroid.useAndroidX=true\nandroid.nonTransitiveRClass=true\nkotlin.code.style=official\n",
        ".gitignore": "build/\n.gradle/\nlocal.properties\n*.iml\n.idea/\n",
        ".github/workflows/build-apk.yml": """name: Build APK
on:
  push:
  workflow_dispatch:
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-java@v4
        with:
          distribution: temurin
          java-version: '17'
      - uses: gradle/actions/setup-gradle@v4
        with:
          gradle-version: '8.9'
      - run: gradle assembleDebug --no-daemon
      - uses: actions/upload-artifact@v4
        with:
          name: app-debug-apk
          path: app/build/outputs/apk/debug/app-debug.apk
""",
        "app/build.gradle": """plugins {
    id 'com.android.application'
    id 'org.jetbrains.kotlin.android'
}
android {
    namespace 'com.parsai.app'
    compileSdk 34
    defaultConfig {
        applicationId 'com.parsai.app'
        minSdk 24
        targetSdk 34
        versionCode 1
        versionName '1.0'
    }
    buildTypes { release { minifyEnabled false } }
    compileOptions {
        sourceCompatibility JavaVersion.VERSION_17
        targetCompatibility JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = '17' }
    buildFeatures { viewBinding true }
}
dependencies {
    implementation 'androidx.core:core-ktx:1.13.1'
    implementation 'androidx.appcompat:appcompat:1.7.0'
    implementation 'com.google.android.material:material:1.12.0'
    implementation 'androidx.constraintlayout:constraintlayout:2.1.4'
    implementation 'androidx.recyclerview:recyclerview:1.3.2'
    implementation 'androidx.cardview:cardview:1.0.0'
    implementation 'androidx.webkit:webkit:1.11.0'
}
""",
        "app/src/main/AndroidManifest.xml": """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <uses-permission android:name="android.permission.INTERNET" />
    <application
        android:allowBackup="true"
        android:icon="@mipmap/ic_launcher"
        android:label="@string/app_name"
        android:supportsRtl="true"
        android:theme="@style/Theme.ParsApp">
        <activity android:name=".MainActivity" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
""",
        "app/src/main/res/values/strings.xml": f'<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <string name="app_name">{name}</string>\n</resources>\n',
        "app/src/main/res/values/themes.xml": """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <style name="Theme.ParsApp" parent="Theme.MaterialComponents.DayNight.NoActionBar">
        <item name="colorPrimary">#003CFF</item>
        <item name="colorPrimaryVariant">#0029B3</item>
        <item name="colorOnPrimary">#FFFFFF</item>
        <item name="colorSecondary">#38A9FF</item>
    </style>
</resources>
""",
        "app/src/main/res/mipmap-xxxhdpi/ic_launcher.png": ic192,
        "app/src/main/res/mipmap-xhdpi/ic_launcher.png": ic96,
    }


WEB_ACTIVITY = """package com.parsai.app

import android.annotation.SuppressLint
import android.os.Bundle
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.webkit.WebViewAssetLoader

class MainActivity : AppCompatActivity() {
    private lateinit var web: WebView

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this)
        setContentView(web)
        val loader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()
        web.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                return loader.shouldInterceptRequest(request.url)
            }
        }
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.settings.allowFileAccess = false
        web.settings.allowContentAccess = false
        web.loadUrl("https://appassets.androidplatform.net/assets/index.html")
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) {
                    web.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })
    }
}
"""

README = """# {name}
Android project generated by Pars AI.

## Build the APK
**GitHub (easiest):** push this folder to a GitHub repository, open Actions > Build APK, then download `app-debug-apk`.
**Android Studio:** File > Open this folder, then Build > Build APK(s).
**Command line:** `gradle assembleDebug` (Gradle 8.9, JDK 17, Android SDK 34) - output in `app/build/outputs/apk/debug/`.

## Install on a phone
Enable Developer options > USB debugging, connect the cable and run `adb install -r app-debug.apk`,
or use the install-by-USB button on the Pars AI site.
"""


def project(mode, name, files=None, html=None):
    """Returns {path: str|bytes} for a ready-to-build project."""
    name = clean_name(name)
    if mode == "web":
        if not isinstance(html, str) or not html.strip() or len(html.encode()) > MAX_BYTES:
            raise Bad("bad_files")
        p = _scaffold(name)
        p[PKG_DIR + "MainActivity.kt"] = WEB_ACTIVITY
        p["app/src/main/assets/index.html"] = html
    elif mode == "native":
        user = clean_files(files, native=True)
        if PKG_DIR + "MainActivity.kt" not in user and PKG_DIR + "MainActivity.java" not in user:
            raise Bad("missing_main_activity")
        p = _scaffold(name)
        p.update(user)
    else:
        raise Bad("bad_mode")
    p["README.md"] = README.format(name=name)
    return p


def make_zip(items, root):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in items.items():
            z.writestr(f"{root}/{path}", data)
    return buf.getvalue()


# ---------------- optional server-side APK build ----------------
_lock = threading.Semaphore(1)


def gradle_bin():
    return os.getenv("GRADLE_BIN") or shutil.which("gradle")


def sdk_dir():
    return os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT")


def can_build():
    return bool(sdk_dir() and gradle_bin())


def build_apk(items):
    if not _lock.acquire(blocking=False):
        raise Busy()
    try:
        with tempfile.TemporaryDirectory() as d:
            for path, data in items.items():
                f = Path(d, path)
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(data if isinstance(data, bytes) else data.encode())
            home = Path(os.getenv("GRADLE_USER_HOME") or HERE / ".gradle-home")
            home.mkdir(exist_ok=True)
            env = {  # deliberately minimal: no SECRET_KEY, no API keys
                "PATH": os.getenv("PATH", ""), "HOME": str(home), "GRADLE_USER_HOME": str(home),
                "ANDROID_HOME": sdk_dir(), "ANDROID_SDK_ROOT": sdk_dir(),
                "JAVA_HOME": os.getenv("JAVA_HOME", ""),
            }
            try:
                r = subprocess.run([gradle_bin(), "assembleDebug", "--no-daemon", "-q"], cwd=d, env=env,
                                   capture_output=True, text=True, timeout=900)
            except subprocess.TimeoutExpired:
                raise BuildError("timeout")
            apk = Path(d, "app/build/outputs/apk/debug/app-debug.apk")
            if r.returncode or not apk.exists():
                raise BuildError((r.stdout + r.stderr)[-3000:])
            return apk.read_bytes()
    finally:
        _lock.release()
