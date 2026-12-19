plugins {
    id("com.android.application")
}

val dshBuildNumber: Int = ((project.findProperty("dshBuildNumber") as String?) ?: "1").toIntOrNull() ?: 1

android {
    namespace = "com.dshblack.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.dshblack.app"
        minSdk = 27
        targetSdk = 34
        versionCode = dshBuildNumber
        versionName = "0.1." + dshBuildNumber
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

dependencies {
    testImplementation("junit:junit:4.13.2")
}
