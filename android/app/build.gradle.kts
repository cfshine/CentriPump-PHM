plugins {
    id("com.android.application")
}

abstract class SyncWebAssetsTask : DefaultTask() {
    @get:InputDirectory
    abstract val sourceDir: DirectoryProperty

    @get:OutputDirectory
    abstract val outputDir: DirectoryProperty

    @TaskAction
    fun syncAssets() {
        val target = outputDir.get().asFile.resolve("web")
        target.deleteRecursively()
        target.mkdirs()
        sourceDir.get().asFile.copyRecursively(target, overwrite = true)
    }
}

val syncWebAssets = tasks.register<SyncWebAssetsTask>("syncWebAssets") {
    sourceDir.set(rootProject.layout.projectDirectory.dir("../src/frontend/web"))
    outputDir.set(layout.buildDirectory.dir("generated/webAssets"))
}

android {
    namespace = "com.centripump.phm"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.centripump.phm"
        minSdk = 26
        targetSdk = 34
        versionCode = 31
        versionName = "0.30.0"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

androidComponents {
    onVariants { variant ->
        variant.sources.assets?.addGeneratedSourceDirectory(
            syncWebAssets,
            SyncWebAssetsTask::outputDir,
        )
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-ktx:1.9.3")
}
