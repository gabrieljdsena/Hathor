import java.util.Properties
import org.gradle.api.tasks.Sync

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.google.devtools.ksp")
}

// Sync server config lives ONLY in local.properties (never hardcoded,
// never committed): API_BASE_URL (e.g. http://192.168.1.10:5051) +
// API_TOKEN (a per-device hth_ key with library:read + library:write).
// Empty values = sync disabled, like desktop.
val localProps = Properties()
val localPropsFile = rootProject.file("local.properties")
if (localPropsFile.exists()) {
    localPropsFile.inputStream().use { stream -> localProps.load(stream) }
}

// Release signing is optional for local debug work. The file lives next to
// settings.gradle.kts and is gitignored; never commit the keystore or passwords.
val keystoreProps = Properties()
val keystorePropsFile = rootProject.file("keystore.properties")
val hasReleaseKeystore = keystorePropsFile.exists()
if (hasReleaseKeystore) {
    keystorePropsFile.inputStream().use { stream -> keystoreProps.load(stream) }
}

fun apiProp(name: String, default: String = ""): String {
    val v = localProps.getProperty(name, default)
        .replace("\\", "\\\\")
        .replace("\"", "\\\"")
    return "\"$v\""
}

android {
    namespace = "com.musicplayer.android"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.musicplayer.android"
        minSdk = 24
        targetSdk = 34
        versionCode = 36
        versionName = "0.4.33-hathor"

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"

        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }

        buildConfigField("String", "API_BASE_URL", apiProp("API_BASE_URL"))
        buildConfigField("String", "API_TOKEN", apiProp("API_TOKEN"))
    }

    signingConfigs {
        if (hasReleaseKeystore) {
            create("release") {
                storeFile = file(keystoreProps.getProperty("storeFile"))
                storePassword = keystoreProps.getProperty("storePassword")
                keyAlias = keystoreProps.getProperty("keyAlias")
                keyPassword = keystoreProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            if (hasReleaseKeystore) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
        isCoreLibraryDesugaringEnabled = true
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    testOptions {
        unitTests {
            // Robolectric needs the real merged resources + manifest.
            isIncludeAndroidResources = true
        }
    }
    // Matches android:extractNativeLibs="true" required by youtubedl-android.
    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }
}

dependencies {
    // Phase 1 engine: real yt-dlp + bundled ffmpeg, no Chaquopy setup in our code.
    implementation(libs.youtubedl.library)
    implementation(libs.youtubedl.ffmpeg)

    // Phase 2: local DB (same table/column names as desktop database.sql) +
    // sync over the Hathor Web API (data/api/SyncApi.kt, stdlib HTTP+JSON).
    implementation(libs.room.runtime)
    implementation(libs.room.ktx)
    ksp(libs.room.compiler)
    implementation(libs.work.runtime)
    // Stream previews (any audio codec incl. opus/webm, which MediaPlayer can't do).
    implementation(libs.media3.exoplayer)

    // Phase 3: ID3 read/write (stock jaudiotagger + desugaring for API < 26 nio use).
    implementation(libs.jaudiotagger)
    coreLibraryDesugaring(libs.desugar.libs)

    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.core.splashscreen)
    implementation(libs.lifecycle.runtime)
    implementation(libs.activity.compose)
    implementation(libs.coroutines.android)
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.compose.material3)
    implementation(libs.compose.icons.core)
    implementation(libs.compose.icons.extended)

    // ---- Testing ----
    // JVM unit tests (fast, no device): Robolectric provides Android/org.json
    // plus an in-memory Room database.
    testImplementation(libs.junit)
    testImplementation(libs.robolectric)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.coroutines.test)
    testImplementation(libs.room.testing)

    // Instrumented tests (AVD / phone): Compose UI + navigation smoke.
    androidTestImplementation(libs.androidx.test.ext.junit)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.androidx.test.rules)
    androidTestImplementation(libs.espresso.core)
    androidTestImplementation(platform(libs.compose.bom))
    androidTestImplementation(libs.compose.ui.test.junit4)
    debugImplementation(libs.compose.ui.test.manifest)
}

// Robolectric normally downloads its Android runtime jars from Maven Central
// inside the test JVM, which is flaky on CI. Resolve them through Gradle once,
// stage them locally, and run Robolectric offline.
//
// The two jars MUST live in separate configurations: they are versions of the
// same Maven module, so a single configuration would conflict-resolve to only
// the newer 15-... jar and the @Config(sdk = [34]) tests would fail on a
// clean runner. Use Sync (not Copy) so stale jars never linger in the stage.
// Keep these versions in sync with the Robolectric version in
// libs.versions.toml.
val robolectricSdk34 by configurations.creating {
    isTransitive = false
}
val robolectricSdk35 by configurations.creating {
    isTransitive = false
}
dependencies {
    robolectricSdk34("org.robolectric:android-all-instrumented:14-robolectric-10818077-i7")
    robolectricSdk35("org.robolectric:android-all-instrumented:15-robolectric-12650502-i7")
}
val syncRobolectricAndroidAll = tasks.register<Sync>("syncRobolectricAndroidAll") {
    from(robolectricSdk34)
    from(robolectricSdk35)
    into(layout.buildDirectory.dir("robolectric-android-all"))
}
tasks.withType<Test>().configureEach {
    dependsOn(syncRobolectricAndroidAll)
    systemProperty("robolectric.offline", "true")
    systemProperty(
        "robolectric.dependency.dir",
        layout.buildDirectory.dir("robolectric-android-all").get().asFile.absolutePath
    )
}
