#!/usr/bin/env python3
# Wake words as tokens for sherpa-onnx keyword spotting (pkgbuilds/plinius-wakeword/keywords.txt).
#
# The keyword spotter takes a keyword as the model's sentencepiece pieces ("HEY PLINIUS" →
# "▁HE Y ▁P LI N I US"); sherpa-onnx's own text2token needs the Python sentencepiece module, which
# is not packaged here. This reads the model's bpe.model (a sentencepiece ModelProto) and splits
# each word as sentencepiece does: the most probable segmentation by the pieces' log probabilities
# (unigram, Viterbi). For the gigaspeech KWS model it gives exactly its keywords.txt.
#
# Usage: tools/kws-tokens.py BPE_MODEL < phrases     one phrase per line, upper case for that model
#        prints "PIECES @PHRASE_WITH_UNDERSCORES" per line, as keywords.txt takes it
#        tools/kws-tokens.py --pieces BPE_MODEL       the normal pieces with their log probabilities,
#        "PIECE<TAB>SCORE" per line (pkgbuilds/plinius-wakeword/pieces.txt: plinius-wakeword splits
#        a wake word set in Settings itself, the same way)
# SPDX-License-Identifier: MIT

import struct
import sys

WORD_START = "▁"
NORMAL = 1          # SentencePiece.Type: the pieces a text is split into
UNIGRAM = 1         # TrainerSpec.ModelType
LONGEST_PIECE = 32


def varint(data, i):
    value = shift = 0
    while True:
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, i


def fields(data):
    """(field number, value) of a protobuf message: an int for varints, bytes otherwise."""
    i = 0
    while i < len(data):
        key, i = varint(data, i)
        number, kind = key >> 3, key & 7
        if kind == 0:
            value, i = varint(data, i)
        elif kind == 1:
            value, i = data[i:i + 8], i + 8
        elif kind == 2:
            n, i = varint(data, i)
            value, i = data[i:i + n], i + n
        elif kind == 5:
            value, i = data[i:i + 4], i + 4
        else:
            raise ValueError(f"unknown protobuf wire type {kind}")
        yield number, value


def load(data):
    """{piece: log probability} of the normal pieces; the model must be a unigram one."""
    pieces = {}
    for number, value in fields(data):
        if number == 1:                                     # ModelProto.pieces
            piece, score, kind = None, 0.0, NORMAL
            for n, v in fields(value):
                if n == 1:
                    piece = v.decode()
                elif n == 2:
                    score = struct.unpack("<f", v)[0]
                elif n == 3:
                    kind = v
            if kind == NORMAL:
                pieces[piece] = score
        elif number == 2:                                   # ModelProto.trainer_spec
            for n, v in fields(value):
                if n == 3 and v != UNIGRAM:
                    raise ValueError("not a unigram sentencepiece model")
    return pieces


def split_word(word, pieces):
    text = WORD_START + word
    # best[end] = (score, start) of the best segmentation of text[:end]
    best = [(0.0, 0)] + [None] * len(text)
    for end in range(1, len(text) + 1):
        for start in range(max(0, end - LONGEST_PIECE), end):
            score = pieces.get(text[start:end])
            if score is not None and best[start] is not None:
                total = best[start][0] + score
                if best[end] is None or total > best[end][0]:
                    best[end] = (total, start)
    if best[-1] is None:
        raise ValueError(f"{word!r} cannot be split into the model's pieces")
    out, end = [], len(text)
    while end:
        start = best[end][1]
        out.append(text[start:end])
        end = start
    return out[::-1]


def tokens(phrase, pieces):
    return [p for word in phrase.split() for p in split_word(word, pieces)]


def main(argv, stdin=sys.stdin, stdout=sys.stdout):
    table = len(argv) == 3 and argv[1] == "--pieces"
    if len(argv) != 2 and not table:
        print("usage: kws-tokens.py [--pieces] BPE_MODEL < phrases", file=sys.stderr)
        return 2
    with open(argv[-1], "rb") as f:
        pieces = load(f.read())
    if table:
        for piece, score in pieces.items():
            print(f"{piece}\t{score!r}", file=stdout)
        return 0
    for line in stdin:
        phrase = line.strip()
        if phrase:
            print(" ".join(tokens(phrase, pieces)), "@" + "_".join(phrase.split()), file=stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
