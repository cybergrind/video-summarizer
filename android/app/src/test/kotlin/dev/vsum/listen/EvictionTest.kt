package dev.vsum.listen

import dev.vsum.listen.logic.evictionCandidates
import org.junit.Assert.assertEquals
import org.junit.Test

class EvictionTest {
    private val items = listOf(
        item("retired"),
        item("skipped", skipped = true),
        item("left"),
        item("unfinished"),
        item("finishedUnaccepted", finished = true),
        item("retiredNoAudio", audioPath = null),
        item("skippedNoAudio", skipped = true, audioPath = null),
    )
    private val manifest = setOf("retired", "skipped", "unfinished", "finishedUnaccepted", "retiredNoAudio", "skippedNoAudio")

    @Test
    fun retiredWithAudioIsEvicted() {
        assertEquals(listOf("retired"), evictionCandidates(items.filter { it.id in setOf("retired", "unfinished", "retiredNoAudio") }, manifest, setOf("retired", "retiredNoAudio")).map { it.id })
    }

    @Test
    fun skippedWithAudioIsEvicted() {
        assertEquals(listOf("skipped"), evictionCandidates(items.filter { it.id in setOf("skipped", "unfinished", "skippedNoAudio") }, manifest, emptySet()).map { it.id })
    }

    @Test
    fun rowsThatLeftTheManifestAreEvicted() {
        assertEquals(listOf("left"), evictionCandidates(items.filter { it.id in setOf("left", "unfinished") }, manifest, emptySet()).map { it.id })
    }

    @Test
    fun unfinishedAndFinishedButUnacceptedAreKept() {
        assertEquals(listOf("retired", "skipped", "left"), evictionCandidates(items, manifest, setOf("retired")).map { it.id })
        assertEquals(listOf("skipped", "left"), evictionCandidates(items, manifest, emptySet()).map { it.id })
    }
}
