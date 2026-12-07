
import java.util.Properties

plugins {
    id("com.android.application")
}

val localProps = Properties().apply {
    val f = File(rootProject.projectDir, "local.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}
val defaultRemoteUrl = (localProps.getProperty("pixelbro.remoteUrl") ?: "https://your-server.example:6969")
    .trim().replace("\"", "")

android {
    namespace = "com.alexanderwitlock.pixelbro"
    compileSdk = 37

    buildFeatures {
        buildConfig = true
    }

    defaultConfig {
        applicationId = "com.alexanderwitlock.pixelbro"
        buildConfigField("String", "DEFAULT_REMOTE", "\"$defaultRemoteUrl\"")
        // Android 13+: Ed25519 (bundle signatures) is built into the platform from API 33
        minSdk = 33
        targetSdk = 36
        // Each build is newer than the last (seconds since 1970): the app updates itself to a higher version code
        versionCode = (System.currentTimeMillis() / 1000).toInt()
        versionName = "1.2"
    }

    // PixelBro's own signing key (certs/, owner-only; made 2026-11-18). Android installs an update only when it is
    // signed with the same key as the installed app, so this key must never change: keep a backup of it.
    val keyFile = File(rootProject.projectDir.parentFile, "certs/android_release.jks")
    val passFile = File(rootProject.projectDir.parentFile, "certs/android_release.pass")
    signingConfigs {
        create("pixelbro") {
            if (keyFile.exists() && passFile.exists()) {
                storeFile = keyFile
                storePassword = passFile.readText().trim()
                keyAlias = "pixelbro"
                keyPassword = passFile.readText().trim()
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            // Release APKs are built unsigned: the server signs them with PixelBro's key when they're deployed
            // (backend/apk_signing.py). A local key, if one is ever put back in certs/, is still used.
            if (keyFile.exists()) signingConfig = signingConfigs.getByName("pixelbro")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    sourceSets["main"].assets.directories.add(layout.buildDirectory.dir("generated/factoryAssets").get().asFile.path)
}

dependencies {
    implementation("androidx.core:core-ktx:1.19.1")
    implementation("androidx.appcompat:appcompat:1.8.0")
    implementation("androidx.webkit:webkit:1.18.0")
    implementation("androidx.biometric:biometric:1.1.0")
    implementation("com.squareup.okhttp3:okhttp:5.5.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")
    // Ed25519 signature checks for updates (Android has no Ed25519 verifier outside Android Keystore)
    implementation("com.google.crypto.tink:tink-android:1.24.0")
    // Gemini Nano on phones that have it (Android AICore), through ML Kit's GenAI Prompt API
    implementation("com.google.mlkit:genai-prompt:1.0.0-beta5")
}

// The built-in copy of the app's screens: the same signed-bundle format the iPhone app uses (ios_app/web), made
// by backend/ios_update.py, plus the update key that pins which remote updates are accepted.
val repoRoot = rootProject.projectDir.parentFile
val factoryDir = layout.buildDirectory.dir("generated/factoryAssets/factory")
val makeFactoryBundle = tasks.register("makeFactoryBundle") {
    inputs.dir(File(repoRoot, "ios_app/web"))
    inputs.file(File(repoRoot, "ios_app/update_key.pub")).optional()
    outputs.dir(factoryDir)
    doLast {
        val out = factoryDir.get().asFile
        out.mkdirs()
        val py = listOf(File(repoRoot, ".venv/bin/python"), File("/usr/bin/python3")).first { it.exists() }
        val proc = ProcessBuilder(py.path, "-c",
            "import json,sys; import backend.ios_update as u; json.dump(u.factory_payload(), open(sys.argv[1],'w'))",
            File(out, "FactoryWebApp.json").path)
            .directory(repoRoot).redirectErrorStream(true).start()
        val log = proc.inputStream.bufferedReader().readText()
        if (proc.waitFor() != 0) throw GradleException("Couldn't build the web bundle: $log")
        val key = File(repoRoot, "ios_app/update_key.pub")
        if (key.exists()) key.copyTo(File(out, "update_key.pub"), overwrite = true)
    }
}
tasks.named("preBuild") { dependsOn(makeFactoryBundle) }
