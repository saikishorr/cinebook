# ML Kit / Firebase components are created by reflection from manifest meta-data at app start.
# R8 full mode drops their unused-looking constructors, which crashes the app on launch.
-keep class * implements com.google.firebase.components.ComponentRegistrar { <init>(); }
-keep class com.google.mlkit.** { <init>(); }
