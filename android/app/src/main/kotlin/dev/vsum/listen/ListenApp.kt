package dev.vsum.listen

import android.app.Application
import dev.vsum.listen.data.AppDatabase
import dev.vsum.listen.data.Settings

class ListenApp : Application() {
    val db: AppDatabase by lazy { AppDatabase.open(this) }
    val settings: Settings by lazy { Settings(this) }
}
