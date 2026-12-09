"""64 bekannte Demo-Songs mit echten YouTube-IDs zum sofortigen Ausprobieren des KO-Turniers."""

from __future__ import annotations

from typing import Any

# Format: (Artist, Title, YouTube_ID, Simulated_Play_Count)
DEMO_SONGS_RAW: list[tuple[str, str, str, int]] = [
    ("Queen", "Bohemian Rhapsody", "fJ9rUzIMcZQ", 89),
    ("Linkin Park", "In The End", "eVTXPUF4Oz4", 84),
    ("The Weeknd", "Blinding Lights", "4NRXx6U8ABQ", 79),
    ("Nirvana", "Smells Like Teen Spirit", "hTWKbfoikeg", 75),
    ("Rick Astley", "Never Gonna Give You Up", "dQw4w9WgXcQ", 72),
    ("Daft Punk", "One More Time", "FGBhQbmPwH8", 68),
    ("Eminem", "Lose Yourself", "_Yhyp-_hX2s", 66),
    ("Michael Jackson", "Billie Jean", "Zi_XLOBDo_Y", 64),
    ("a-ha", "Take On Me", "djV11Xbc914", 62),
    ("Toto", "Africa", "FTQbiNvZqaY", 60),
    ("Avicii", "Levels", "_ovdm2yX4MA", 58),
    ("System Of A Down", "Chop Suey!", "CSvFpBOe8eY", 57),
    ("Arctic Monkeys", "Do I Wanna Know?", "bpOSxM0rNPM", 55),
    ("Red Hot Chili Peppers", "Californication", "YlUKcNNmywk", 54),
    ("Oasis", "Wonderwall", "bx1Bh8ZvH84", 52),
    ("Coldplay", "Viva La Vida", "dvgZkm1xWPE", 51),
    ("Fleetwood Mac", "Dreams", "mrZRURcb1cM", 49),
    ("AC/DC", "Back In Black", "pAgnJDJN4VA", 48),
    ("Gorillaz", "Feel Good Inc.", "HyHNuVaZJ-k", 47),
    ("M83", "Midnight City", "dX3k_QDnzHE", 46),
    ("Outkast", "Hey Ya!", "PWgvGjAhvIw", 45),
    ("Radiohead", "Creep", "XFkzRNyygfk", 44),
    ("Billie Eilish", "bad guy", "DyDfgMOUjCI", 43),
    ("Imagine Dragons", "Believer", "7wtfhZwyrcc", 42),
    ("Dua Lipa", "Levitating", "TUVcZfQe-Kw", 41),
    ("The Killers", "Mr. Brightside", "gGdGFtwCNBE", 40),
    ("Green Day", "Boulevard Of Broken Dreams", "Soa3gO7tL-c", 39),
    ("Kendrick Lamar", "HUMBLE.", "tvTRZJ-4EyI", 38),
    ("Travis Scott", "SICKO MODE", "6ONRf7h3Mdk", 37),
    ("Metallica", "Enter Sandman", "CD-E-LDc384", 36),
    ("Guns N' Roses", "Sweet Child O' Mine", "1w7OgIMMRc4", 35),
    ("Bon Jovi", "Livin' On A Prayer", "lDK9QqIzhwk", 34),
    ("ABBA", "Dancing Queen", "xFrGuyw1V8s", 33),
    ("Earth, Wind & Fire", "September", "Gs069dndIYk", 32),
    ("Eagles", "Hotel California", "09839DpTctU", 31),
    ("Led Zeppelin", "Stairway To Heaven", "QkF3oxziUI4", 30),
    ("Pink Floyd", "Another Brick In The Wall", "YR5ApYxkU-U", 29),
    ("David Bowie", "Heroes", "lXgkuM2NhYI", 28),
    ("Depeche Mode", "Enjoy The Silence", "aGSKrC7dGcY", 27),
    ("Rammstein", "Du Hast", "W3q8Od5qJio", 26),
    ("Peter Fox", "Haus am See", "gMqIuAJ92tM", 25),
    ("Die Ärzte", "Schrei nach Liebe", "6X9CEi8wkBc", 24),
    ("Seeed", "Ding", "_yWU0lFghxU", 23),
    ("Cro", "Easy", "4wOoLLDXbDY", 22),
    ("Apache 207", "Roller", "43gm3CJePn0", 21),
    ("K.I.Z", "Hurra die Welt geht unter", "XTPGpBBwt1w", 20),
    ("Kraftklub", "Songs für Liam", "b6E1lL4f8pQ", 19),
    ("Calvin Harris", "Summer", "ebXbLfLACGM", 18),
    ("David Guetta ft. Sia", "Titanium", "JRfuAukYTKg", 17),
    ("Swedish House Mafia", "Don't You Worry Child", "1y6smkh6c-0", 16),
    ("Darude", "Sandstorm", "y6120QOlsfU", 15),
    ("C418", "Sweden (Minecraft)", "aBkTkxKDduc", 14),
    ("Toby Fox", "Megalovania", "wDgQdr8ZkTw", 13),
    ("YOASOBI", "Idol", "ZRtdQ81jPUQ", 12),
    ("Kenshi Yonezu", "KICK BACK", "M2cckDmNLMI", 11),
    ("Bruno Mars", "Uptown Funk", "OPf0YbXqDm0", 10),
    ("Adele", "Rolling in the Deep", "rYEDA3JcQqw", 9),
    ("Rihanna", "Umbrella", "CvBfHwUxHIk", 8),
    ("Kanye West", "Stronger", "PsO6ZnUZI0g", 7),
    ("Dr. Dre ft. Snoop Dogg", "Still D.R.E.", "_CL6n0FJZpk", 6),
    ("2Pac", "California Love", "5wBTdfAkqGU", 5),
    ("Post Malone", "Circles", "wXhTHyIgQ_U", 4),
    ("Harry Styles", "As It Was", "H5v3kku4y6Q", 3),
    ("Tame Impala", "The Less I Know The Better", "2SUwOgmvzK4", 2),
]


def get_demo_songs() -> list[dict[str, Any]]:
    songs: list[dict[str, Any]] = []
    for artist, title, yt_id, plays in DEMO_SONGS_RAW:
        songs.append(
            {
                "norm_key": f"demo:{yt_id}",
                "artist": artist,
                "title": title,
                "play_count": plays,
                "url": f"https://www.youtube.com/watch?v={yt_id}",
                "youtube_id": yt_id,
                "spotify_id": "",
                "thumbnail": f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg",
                "source_bot": "Demo-Musikbot",
            }
        )
    return songs
