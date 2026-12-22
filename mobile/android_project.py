"""Isolated unsigned APK. Gradle never needs the signing directory or pairing keys."""
from pathlib import Path
import os
import shutil
import subprocess

SETTINGS = """pluginManagement { repositories { google(); mavenCentral() } }
dependencyResolutionManagement { repositories { google(); mavenCentral() } }
rootProject.name = 'StrapLab'
"""
BUILD = """plugins { id 'com.android.application' version '8.11.1' }
android {
    namespace 'local.straplab.phone'
    compileSdk 36
    buildToolsVersion '36.0.0'
    defaultConfig {
        applicationId 'local.straplab.phone'
        minSdk 29
        targetSdk 36
    }
    compileOptions {
        sourceCompatibility JavaVersion.VERSION_11
        targetCompatibility JavaVersion.VERSION_11
    }
    sourceSets {
        main {
            manifest.srcFile 'AndroidManifest.xml'
            java.srcDirs = ['src']
            // Legacy direct-client reference is only used in host regression tests.
            java.exclude '**/PhoneDrive.java'
            res.srcDirs = ['res']
            assets.srcDirs = ['assets']
        }
    }
    buildTypes {
        release { minifyEnabled true
            proguardFiles getDefaultProguardFile('proguard-android-optimize.txt'), 'rules.pro'
        }
    }
    lint { checkReleaseBuilds true }
}
"""


def assemble(android: Path, work: Path, sdk: Path):
    # Only public resources, the launcher and Java sources enter this build.
    (work/'settings.gradle').write_text(SETTINGS)
    (work/'build.gradle').write_text(BUILD)
    # Keep the canonical certificate path checked by the signed update and restore tools.
    (work/'gradle.properties').write_text('android.useAndroidX=true\nandroid.enableResourceOptimizations=false\n')
    (work/'local.properties').write_text('sdk.dir=' + str(sdk.resolve()) + '\n')
    (work/'rules.pro').write_text('-keep class local.straplab.phone.** { *; }\n')
    shutil.copytree(android/'src', work/'src')
    manifest = (android/'AndroidManifest.xml').read_text()
    (work/'AndroidManifest.xml').write_text(manifest.replace('package="local.straplab.phone"', ''))
    cmd = ['gradle', '--no-daemon', '--max-workers=3']
    if os.environ.get('STRAP_GRADLE_OFFLINE') == '1':
        cmd.append('--offline')
    subprocess.run([*cmd, 'assembleRelease'], cwd=work, check=True)
    apk, = (work/'build/outputs/apk/release').glob('*-unsigned.apk')
    return apk
