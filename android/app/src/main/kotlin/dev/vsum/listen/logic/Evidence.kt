package dev.vsum.listen.logic

import dev.vsum.listen.data.Item
import dev.vsum.listen.model.json
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.serializer

/** Item columns `reasonTags` / `assessTags` / `overlaps` / `links` hold a JSON array of strings. */
fun listJson(values: List<String>): String = json.encodeToString(ListSerializer(String.serializer()), values)

/** Inverse of [listJson]; anything unparseable (legacy rows, blanks) reads as empty. */
fun listFrom(text: String): List<String> =
    if (text.isBlank()) emptyList()
    else runCatching { json.decodeFromString(ListSerializer(String.serializer()), text) }.getOrDefault(emptyList())

/** One evidence line: the vault [target] (without brackets / alias) and the [label] to show. */
data class Evidence(val target: String, val label: String, val overlap: Boolean)

/** `[[videos/abc|Alias]]` → ("videos/abc", "Alias"); `videos/abc` → ("videos/abc", null). */
internal fun parseLink(raw: String): Pair<String, String?> {
    val inner = raw.trim().removePrefix("[[").removeSuffix("]]")
    val bar = inner.indexOf('|')
    return if (bar >= 0) inner.substring(0, bar).trim() to inner.substring(bar + 1).trim().ifBlank { null }
    else inner to null
}

private fun resolve(raw: String, titles: Map<String, String>, overlap: Boolean): Evidence {
    val (target, alias) = parseLink(raw)
    val id = target.substringAfterLast('/')
    val label = if (target.startsWith("videos/")) titles[id] ?: alias ?: target else alias ?: target
    return Evidence(target, label, overlap)
}

/** Overlaps first, then the ranker's links; `videos/<id>` resolves to a local title when we have the item. */
fun evidenceOf(item: Item, items: List<Item>): List<Evidence> {
    val titles = items.associate { it.id to it.title }
    val overlaps = listFrom(item.overlaps).map { resolve(it, titles, overlap = true) }
    val seen = overlaps.map { it.target }.toMutableSet()
    val links = listFrom(item.links).mapNotNull { raw -> resolve(raw, titles, overlap = false).takeIf { seen.add(it.target) } }
    return overlaps + links
}

/** Everything the verdict area shows: the caption line, the tag chips and the evidence list. */
data class VerdictInfo(val caption: String?, val tags: List<String>, val evidence: List<Evidence>) {
    /** Titles of the overlaps a dispute would argue against. */
    val disputedOverlaps: List<String> get() = evidence.filter { it.overlap }.map { it.label }
}

/** Curator tags first (they decided the verdict), then the ranker's, de-duplicated. */
fun verdictTags(item: Item): List<String> = (listFrom(item.assessTags) + listFrom(item.reasonTags)).filter { it.isNotBlank() }.distinct()

fun verdictInfo(item: Item, items: List<Item>): VerdictInfo = VerdictInfo(verdictCaption(item), verdictTags(item), evidenceOf(item, items))
