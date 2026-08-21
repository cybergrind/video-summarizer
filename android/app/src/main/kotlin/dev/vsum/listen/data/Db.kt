package dev.vsum.listen.data

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.Upsert
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.Event
import dev.vsum.listen.model.RemoteEvent
import dev.vsum.listen.sync.SyncStore
import kotlinx.coroutines.flow.Flow

@Dao
interface ItemDao {
    /** Same order as [dev.vsum.listen.logic.queueOrder]: priority asc (nulls last), newest run first, manifest order. */
    @Query("SELECT * FROM items ORDER BY priority IS NULL, priority, run DESC, sortKey") fun observe(): Flow<List<Item>>
    @Query("SELECT * FROM items ORDER BY priority IS NULL, priority, run DESC, sortKey") suspend fun all(): List<Item>
    @Query("SELECT * FROM items WHERE id = :id") suspend fun get(id: String): Item?
    @Upsert suspend fun upsert(items: List<Item>)
    @Query("DELETE FROM items WHERE id IN (:ids)") suspend fun delete(ids: List<String>)
    @Query("UPDATE items SET positionS = :posS, positionDirty = 1 WHERE id = :id") suspend fun savePosition(id: String, posS: Double)
    @Query("UPDATE items SET finished = 1 WHERE id = :id") suspend fun markFinished(id: String)
    @Query("UPDATE items SET rating = :rating WHERE id = :id") suspend fun setRating(id: String, rating: Int)
    @Query("UPDATE items SET skipped = :skipped WHERE id = :id") suspend fun setSkipped(id: String, skipped: Boolean)
    /** debug hook (`--es fake_segments`): inject segments locally until the next sync replaces them. */
    @Query("UPDATE items SET segments = :segmentsJson WHERE id = :id") suspend fun setSegments(id: String, segmentsJson: String)
}

@Dao
interface EventDao {
    @Query("SELECT * FROM events WHERE synced = 0 ORDER BY ts") suspend fun pending(): List<Event>
    @Query("UPDATE events SET synced = 1 WHERE id IN (:ids)") suspend fun markSynced(ids: List<String>)
    @Query("SELECT * FROM events WHERE type IN ('finished', 'skip', 'dispute') ORDER BY ts") suspend fun retirementEvents(): List<Event>
    @Query("SELECT * FROM events WHERE type IN ('ask', 'ask_reopen') ORDER BY ts") suspend fun asks(): List<Event>
    @Insert(onConflict = OnConflictStrategy.REPLACE) suspend fun add(event: Event)
    @Query("SELECT COUNT(*) FROM events WHERE synced = 0") fun observePending(): Flow<Int>
    /** asks sent from this device, newest first (status comes from remote_events). */
    @Query("SELECT * FROM events WHERE type IN ('ask', 'ask_reopen') ORDER BY ts DESC") fun observeAsks(): Flow<List<Event>>
}

@Dao
interface AudioUploadDao {
    @Query("SELECT * FROM audio_uploads WHERE state = 'pending' ORDER BY ts") suspend fun pending(): List<AudioUpload>
    @Query("SELECT * FROM audio_uploads ORDER BY ts") suspend fun all(): List<AudioUpload>
    @Query("SELECT * FROM audio_uploads ORDER BY ts") fun observe(): Flow<List<AudioUpload>>
    @Query("SELECT COUNT(*) FROM audio_uploads WHERE state = 'pending'") fun observePending(): Flow<Int>
    @Upsert suspend fun save(upload: AudioUpload)
}

@Dao
interface RemoteEventDao {
    @Query("SELECT * FROM remote_events ORDER BY ts") suspend fun all(): List<RemoteEvent>
    @Query("SELECT * FROM remote_events ORDER BY ts") fun observe(): Flow<List<RemoteEvent>>
    @Upsert suspend fun save(events: List<RemoteEvent>)
}

val MIGRATION_1_2 = object : Migration(1, 2) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE items ADD COLUMN views INTEGER")
        db.execSQL("ALTER TABLE items ADD COLUMN published TEXT")
    }
}

val MIGRATION_2_3 = object : Migration(2, 3) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE items ADD COLUMN priority INTEGER")
    }
}

val MIGRATION_3_4 = object : Migration(3, 4) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE items ADD COLUMN skipped INTEGER NOT NULL DEFAULT 0")
        db.execSQL("ALTER TABLE items ADD COLUMN summarized INTEGER NOT NULL DEFAULT 1")
        db.execSQL("ALTER TABLE items ADD COLUMN verdict TEXT")
        db.execSQL("ALTER TABLE items ADD COLUMN rankerPriority INTEGER")
        db.execSQL("ALTER TABLE items ADD COLUMN reason TEXT")
        db.execSQL("ALTER TABLE items ADD COLUMN assessReason TEXT")
    }
}

/** v5: feedback capture — events gain position_s/tag/verdict/ask and a nullable video (asks); voice-note uploads; read-back events; item tags/disputed. */
val MIGRATION_4_5 = object : Migration(4, 5) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE items ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
        db.execSQL("ALTER TABLE items ADD COLUMN disputed INTEGER NOT NULL DEFAULT 0")
        // `video` becomes nullable: SQLite cannot alter a column, so rebuild the outbox table
        db.execSQL(
            "CREATE TABLE events_new (id TEXT NOT NULL PRIMARY KEY, ts TEXT NOT NULL, video TEXT, device TEXT NOT NULL, type TEXT NOT NULL, " +
                "posS REAL, value INTEGER, text TEXT, positionS REAL, tag TEXT, verdict TEXT, ask TEXT, synced INTEGER NOT NULL)",
        )
        db.execSQL("INSERT INTO events_new (id, ts, video, device, type, posS, value, text, synced) SELECT id, ts, video, device, type, posS, value, text, synced FROM events")
        db.execSQL("DROP TABLE events")
        db.execSQL("ALTER TABLE events_new RENAME TO events")
        db.execSQL(
            "CREATE TABLE IF NOT EXISTS audio_uploads (id TEXT NOT NULL PRIMARY KEY, video TEXT NOT NULL, device TEXT NOT NULL, ts TEXT NOT NULL, " +
                "positionS REAL NOT NULL, localPath TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL, lastError TEXT, remotePath TEXT)",
        )
        db.execSQL(
            "CREATE TABLE IF NOT EXISTS remote_events (id TEXT NOT NULL PRIMARY KEY, ts TEXT NOT NULL, type TEXT NOT NULL, video TEXT, text TEXT, " +
                "positionS REAL, lang TEXT, error TEXT, ask TEXT)",
        )
    }
}

/** v6: explainability — ranker/curator tags, overlaps and evidence links per item, stored as JSON arrays of strings. */
val MIGRATION_5_6 = object : Migration(5, 6) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE items ADD COLUMN reasonTags TEXT NOT NULL DEFAULT '[]'")
        db.execSQL("ALTER TABLE items ADD COLUMN assessTags TEXT NOT NULL DEFAULT '[]'")
        db.execSQL("ALTER TABLE items ADD COLUMN overlaps TEXT NOT NULL DEFAULT '[]'")
        db.execSQL("ALTER TABLE items ADD COLUMN links TEXT NOT NULL DEFAULT '[]'")
    }
}

/** v7 audio_uploads: nullable `video` (audio asks) + `kind`; SQLite cannot drop NOT NULL, so the table is rebuilt. */
const val AUDIO_UPLOADS_V7_SQL =
    "CREATE TABLE IF NOT EXISTS audio_uploads_new (id TEXT NOT NULL PRIMARY KEY, video TEXT, device TEXT NOT NULL, ts TEXT NOT NULL, " +
        "positionS REAL NOT NULL, localPath TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL, lastError TEXT, remotePath TEXT, " +
        "kind TEXT NOT NULL DEFAULT 'note')"

val MIGRATION_6_7 = object : Migration(6, 7) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL(AUDIO_UPLOADS_V7_SQL)
        db.execSQL(
            "INSERT INTO audio_uploads_new (id, video, device, ts, positionS, localPath, state, attempts, lastError, remotePath) " +
                "SELECT id, video, device, ts, positionS, localPath, state, attempts, lastError, remotePath FROM audio_uploads",
        )
        db.execSQL("DROP TABLE audio_uploads")
        db.execSQL("ALTER TABLE audio_uploads_new RENAME TO audio_uploads")
    }
}

/** v8: remote_events keeps the sender's `device` (audio asks are matched to the server's `ask` event by device + ts). */
val MIGRATION_7_8 = object : Migration(7, 8) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE remote_events ADD COLUMN device TEXT")
    }
}

/** v9: ad segments per item (JSON array of Segment), default none. */
val MIGRATION_8_9 = object : Migration(8, 9) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE items ADD COLUMN segments TEXT NOT NULL DEFAULT '[]'")
    }
}

/** v10: full publication instant per item (ISO-8601 string, nullable); the day-only `published` stays for old servers. */
const val ITEMS_V10_SQL = "ALTER TABLE items ADD COLUMN publishedAt TEXT"

val MIGRATION_9_10 = object : Migration(9, 10) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL(ITEMS_V10_SQL)
    }
}

/** v11: when the phone first saw each item (ISO instant, "" = unknown for rows older than this version). */
const val ITEMS_V11_SQL = "ALTER TABLE items ADD COLUMN addedAt TEXT NOT NULL DEFAULT ''"

val MIGRATION_10_11 = object : Migration(10, 11) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL(ITEMS_V11_SQL)
    }
}

@Database(entities = [Item::class, Event::class, AudioUpload::class, RemoteEvent::class], version = 11, exportSchema = false)
abstract class AppDatabase : RoomDatabase() {
    abstract fun items(): ItemDao
    abstract fun events(): EventDao
    abstract fun uploads(): AudioUploadDao
    abstract fun remoteEvents(): RemoteEventDao

    companion object {
        fun open(context: Context): AppDatabase =
            Room.databaseBuilder(context, AppDatabase::class.java, "listen.db")
                .addMigrations(MIGRATION_1_2, MIGRATION_2_3, MIGRATION_3_4, MIGRATION_4_5, MIGRATION_5_6, MIGRATION_6_7, MIGRATION_7_8, MIGRATION_8_9, MIGRATION_9_10, MIGRATION_10_11).build()
    }
}

class RoomSyncStore(private val db: AppDatabase) : SyncStore {
    override suspend fun pendingEvents() = db.events().pending()
    override suspend fun markSynced(ids: Collection<String>) = db.events().markSynced(ids.toList())
    override suspend fun retirementEvents() = db.events().retirementEvents()
    override suspend fun asks() = db.events().asks()
    override suspend fun items() = db.items().all()
    override suspend fun upsert(items: List<Item>) = db.items().upsert(items)
    override suspend fun delete(ids: Collection<String>) = db.items().delete(ids.toList())
    override suspend fun addEvent(event: Event) = db.events().add(event)
    override suspend fun pendingUploads() = db.uploads().pending()
    override suspend fun saveUpload(upload: AudioUpload) = db.uploads().save(upload)
    override suspend fun uploads() = db.uploads().all()
    override suspend fun remoteEvents() = db.remoteEvents().all()
    override suspend fun saveRemoteEvents(events: List<RemoteEvent>) = db.remoteEvents().save(events)
}
