"""Program keys. The prefix of a guid says which source it came from."""


def guid_source(guid) -> str:
    """Old rows have no prefix other than plex://, so anything else is Plex."""
    g = guid or ""
    if g.startswith("sd:"):
        return "sd"
    if g.startswith("xmltv:"):
        return "xmltv"
    return "plex"


def make_xmltv(source_id, key) -> str:
    return f"xmltv:{source_id}:{key}"


def make_sd(program_id) -> str:
    return f"sd:{program_id}"
