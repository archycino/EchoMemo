"""Stored direction and names exposed when reading either endpoint."""

RELATION_FIELDS = {
    "updates": ("updates", "updated_by"),
    "extends": ("extends", "extended_by"),
    "derives": ("derives", "derived_from"),
    "caused_by": ("caused_by", "causes"),
    "succeeds_topic": ("succeeds_topic", "succeeded_by_topic"),
    "wikilink": ("wikilinks", "linked_from"),
}
WRITTEN_RELATIONS = RELATION_FIELDS.keys() - {"wikilink"}
