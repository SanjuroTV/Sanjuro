"""Names folded for comparison: "Science-Fiction", "science fiction" and "Science Fiction" all fold to
"sciencefiction", and "Beavis & Butt-head" to "beavisandbutthead". Accents, case, spaces and punctuation go;
"&" reads as "and"."""

import unicodedata


def fold(text):
    text = unicodedata.normalize("NFKD", text or "").casefold().replace("&", "and")
    return "".join(ch for ch in text if ch.isalnum())
