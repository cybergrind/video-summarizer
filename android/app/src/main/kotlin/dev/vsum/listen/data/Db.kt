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
import dev.vsum.listen.model.Event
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
}

@Dao
interface EventDao {
    @Query("SELECT * FROM events WHERE synced = 0 ORDER BY ts") suspend fun pending(): List<Event>
    @Query("UPDATE events SET synced = 1 WHERE id IN (:ids)") suspend fun markSynced(ids: List<String>)
    @Query("SELECT DISTINCT video FROM events WHERE synced = 1 AND type IN ('finished', 'skip')") suspend fun acceptedRetired(): List<String>
    @Insert(onConflict = OnConflictStrategy.REPLACE) suspend fun add(event: Event)
    @Query("SELECT COUNT(*) FROM events WHERE synced = 0") fun observePending(): Flow<Int>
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

@Database(entities = [Item::class, Event::class], version = 4, exportSchema = false)
abstract class AppDatabase : RoomDatabase() {
    abstract fun items(): ItemDao
    abstract fun events(): EventDao

    companion object {
        fun open(context: Context): AppDatabase =
            Room.databaseBuilder(context, AppDatabase::class.java, "listen.db").addMigrations(MIGRATION_1_2, MIGRATION_2_3, MIGRATION_3_4).build()
    }
}

class RoomSyncStore(private val db: AppDatabase) : SyncStore {
    override suspend fun pendingEvents() = db.events().pending()
    override suspend fun markSynced(ids: Collection<String>) = db.events().markSynced(ids.toList())
    override suspend fun acceptedRetired() = db.events().acceptedRetired().toSet()
    override suspend fun items() = db.items().all()
    override suspend fun upsert(items: List<Item>) = db.items().upsert(items)
    override suspend fun delete(ids: Collection<String>) = db.items().delete(ids.toList())
    override suspend fun addEvent(event: Event) = db.events().add(event)
}
