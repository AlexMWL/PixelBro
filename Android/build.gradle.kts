buildscript {
    dependencies {
        // A newer Kotlin than AGP 9 bundles: ML Kit's GenAI library is built with Kotlin 2.4
        classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:2.4.21")
    }
}

plugins {
    id("com.android.application") version "9.5.1" apply false
}
