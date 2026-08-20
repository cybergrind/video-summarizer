package dev.vsum.listen.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.verdictInfo

/**
 * The verdict area (review finding 5): caption ("demote · why", "disputed"), the curator/ranker tags as small chips
 * and the evidence — overlaps (↔) and the ranker's vault links (→) — with local titles where the id is in the queue.
 * [compact] (queue rows) caps the evidence at three lines. [trailing] sits at the end of the caption line (Disagree).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun VerdictBlock(item: Item, all: List<Item>, extra: String? = null, compact: Boolean = false, trailing: @Composable RowScope.() -> Unit = {}) {
    val info = verdictInfo(item, all)
    val caption = listOfNotNull(info.caption, if (item.disputed) "disputed" else null, extra).joinToString("  ·  ")
    if (caption.isEmpty() && info.tags.isEmpty() && info.evidence.isEmpty()) return
    Column {
        if (caption.isNotEmpty()) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(caption, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.secondary, maxLines = 2, modifier = Modifier.weight(1f))
                trailing()
            }
        }
        if (info.tags.isNotEmpty()) {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                info.tags.forEach { tag ->
                    Text(
                        tag, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSecondaryContainer,
                        modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(MaterialTheme.colorScheme.secondaryContainer).padding(6.dp, 1.dp),
                    )
                }
            }
        }
        val shown = if (compact) info.evidence.take(3) else info.evidence
        shown.forEach { ev ->
            Text(
                (if (ev.overlap) "↔ overlaps: " else "→ ") + ev.label,
                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.tertiary, maxLines = 1,
            )
        }
        if (shown.size < info.evidence.size) Text("… +${info.evidence.size - shown.size} more", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.tertiary)
    }
}
