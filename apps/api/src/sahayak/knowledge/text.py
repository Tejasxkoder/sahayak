"""Small text helpers shared by the local embedder and the keyword part of search."""

from __future__ import annotations

import re

TOKEN_RE = re.compile(r"\w+", re.UNICODE)


# Words that say nothing about the topic, in English and in Hinglish. Without them every
# question looks a little like every article.
def _words(block: str) -> frozenset[str]:
    return frozenset(block.split())


STOPWORDS = _words(
    "a an the and or but if of to in on at by for with from as is are was were be been being "
    "am do does did done have has had having it its this that these those i me my we our you "
    "your they their he she him her what which who whom when where why how can could will "
    "would should may might not no yes so than then there here also any all some about into "
    "over after before up down out just very please tell know want need get got "
    "policy policies info information detail details "
    "hai hain tha thi ho hoga hogi hoon kya ka ki ke ko se me mein par pe aur ya bhi toh "
    "mera meri mere mujhe main hum aap apna apni kaise kab kitna kitne kitni kyun kaun yeh "
    "ye woh wo nahi nahin kar karna karo kara kiya raha rahi rahe sakta sakti sakte chahiye "
    "chahta liye baad aaya aaye gaya gayi lena dena lagta lagte lagti hota hoti hote milega "
    "milta kahan karun karte kare karen wala wali "
    "है हैं था थी थे का की के को से में पर और या भी तो मेरा मेरी मेरे क्या कैसे कब"
)


def _singular(word: str) -> str:
    if len(word) >= 6 and word.endswith("ies"):
        return word[:-3] + "y"  # deliveries -> delivery
    if len(word) >= 5 and word.endswith(("sses", "shes", "ches", "xes")):
        return word[:-2]  # dresses -> dress
    if len(word) >= 4 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def stem(word: str) -> str:
    """A very light stemmer so that refund, refunds and refunded meet, and so do change,
    changes and changing. It only has to be consistent, not correct."""
    word = _singular(word)
    if len(word) >= 9 and word.endswith("ation"):
        word = word[:-5]  # cancellation -> cancell
    elif len(word) >= 6 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) >= 5 and word.endswith("ed"):
        word = word[:-2]
    if len(word) >= 4 and word[-1] == word[-2] and word[-1] not in "aeiouls":
        word = word[:-1]  # shipping -> shipp -> ship
    elif len(word) >= 5 and word.endswith("ll"):
        word = word[:-1]  # cancell -> cancel
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]  # change and changing meet at "chang"
    if len(word) >= 7 and word.endswith("ment"):
        word = word[:-4]  # payment -> pay
    return word


def terms(text: str) -> list[str]:
    """The words of a text that carry meaning, lower-cased and lightly stemmed, in order."""
    return [stem(w) for w in TOKEN_RE.findall(text.lower()) if w not in STOPWORDS and len(w) > 1]
