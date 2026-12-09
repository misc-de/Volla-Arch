# gnome-keyring-plinius 0003: the key of a keyring file comes from its password through scrypt.
#
# The login keyring opens with the lock screen's PIN; with upstream's 1000 to 4096 rounds of
# SHA-256 a copied file gives up a six-digit PIN within seconds. Patched, keyrings are written
# with scrypt (hash byte 1, N = 2^17, r = 8, p = 1) and files of the old kind are still read.
#
# gkm-secret-binary.c of the prepared tree (from the source cache): its key derivation and the
# AES helpers around it are compiled for the host with egg_symkey_generate_simple from the same
# tree and small stand-ins for the secure memory and the master password. The scrypt result is
# compared with Python's hashlib.scrypt; the header lines of the writer and the reader are
# checked in the prepared source.

import hashlib
import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

KEYRING = PKG / "gnome-keyring-plinius"
PATCH = next(KEYRING.glob("0003-secret-store-Derive-the-keyring-s-key-with-scrypt.patch"))
SALT = b"\x01\x02\x03\x04\x05\x06\x07\x08"

HARNESS = r"""
#include <glib.h>
#include <gcrypt.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Stand-ins: secure memory is plain memory here, the buffer and the master password minimal */
static void *egg_secure_alloc (size_t n) { return calloc (1, n); }
static void egg_secure_free (void *p) { free (p); }
static void egg_secure_clear (void *p, size_t n) { memset (p, 0, n); }
typedef struct { guchar *buf; gsize len; } EggBuffer;
typedef struct { const gchar *password; gsize n_password; } GkmSecret;
static const gchar *gkm_secret_get_password (GkmSecret *s, gsize *n)
{
	*n = s->n_password;
	return s->password;
}

@SYMKEY@

@CODE@

static void hex (const guchar *p, gsize n)
{
	for (gsize i = 0; i < n; i++)
		printf ("%02x", p[i]);
}

static guchar salt[8] = { 1, 2, 3, 4, 5, 6, 7, 8 };

int main (int argc, char **argv)
{
	gcry_check_version (NULL);
	if (argc == 5 && !strcmp (argv[1], "derive")) {
		/* derive HASH ITERATIONS PASSWORD ("-" for none): key and IV in hex, or "fail" */
		guchar *key = NULL, *iv = NULL;
		const char *pw = strcmp (argv[4], "-") ? argv[4] : NULL;
		if (!derive_key (atoi (argv[2]), pw, pw ? strlen (pw) : 0, salt, atoi (argv[3]),
		                 &key, &iv)) {
			printf ("fail\n");
			return 0;
		}
		hex (key, 16);
		printf (" ");
		hex (iv, 16);
		printf ("\n");
		egg_secure_free (key);
		g_free (iv);
		return 0;
	}
	if (argc == 6 && !strcmp (argv[1], "roundtrip")) {
		/* roundtrip HASH ITERATIONS WRITE-PASSWORD READ-PASSWORD: "same", "differs" or "fail" */
		guchar plain[64], data[64];
		GkmSecret writer = { argv[4], strlen (argv[4]) };
		GkmSecret reader = { argv[5], strlen (argv[5]) };
		EggBuffer buffer = { data, sizeof data };
		int hash = atoi (argv[2]), iterations = atoi (argv[3]);
		for (gsize i = 0; i < sizeof plain; i++)
			plain[i] = (guchar) (i * 7 + 3);
		memcpy (data, plain, sizeof data);
		if (!encrypt_buffer (&buffer, &writer, hash, salt, iterations)) {
			printf ("fail\n");
			return 0;
		}
		if (!memcmp (data, plain, sizeof data)) {
			printf ("not encrypted\n");
			return 0;
		}
		if (!decrypt_buffer (&buffer, &reader, hash, salt, iterations)) {
			printf ("fail\n");
			return 0;
		}
		printf ("%s\n", memcmp (data, plain, sizeof data) ? "differs" : "same");
		return 0;
	}
	return 2;
}
"""


def block(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("gnome-keyring-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "gnome-keyring"


@pytest.fixture(scope="module")
def binary_c(prepared):
    return (prepared / "pkcs11/secret-store/gkm-secret-binary.c").read_text()


@pytest.fixture(scope="module")
def harness(prepared, binary_c, tmp_path_factory):
    d = tmp_path_factory.mktemp("keyring-scrypt")
    symkey = (prepared / "egg/egg-symkey.c").read_text()
    code = block(binary_c, "#define HASH_ITERATED 0", "\n}\n\nstatic gboolean\ndecrypt_buffer")
    code = code[:-len("static gboolean\ndecrypt_buffer")]
    code += block(binary_c, "static gboolean\ndecrypt_buffer", "\n\treturn TRUE;\n}\n")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@SYMKEY@", "gboolean\n" + block(
        symkey, "egg_symkey_generate_simple (int cipher_algo", "\n}\n")).replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=("glib-2.0", "libgcrypt"))


def run(prog, *args):
    r = subprocess.run([str(prog), *map(str, args)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def expected(password, n):
    dk = hashlib.scrypt(password, salt=SALT, n=n, r=8, p=1, maxmem=1 << 30, dklen=32)
    return f"{dk[:16].hex()} {dk[16:].hex()}"


@pytest.mark.parametrize("password", ["123456", "a longer own password ÄÖÜ", ""])
def test_scrypt_key_and_iv_are_scrypt_of_the_password(harness, password):
    """Key and IV are the 32 bytes of scrypt(password, salt, N, r=8, p=1), key first."""
    assert run(harness, "derive", 1, 1 << 14, password or "-") == expected(password.encode(),
                                                                         1 << 14)


def test_scrypt_differs_from_the_iterated_hash(harness):
    """The same password and salt give another key than upstream's SHA-256 rounds."""
    old = run(harness, "derive", 0, 2000, "123456")
    assert old != "fail" and old != run(harness, "derive", 1, 1 << 14, "123456")


@pytest.mark.parametrize("n", [1 << 13, 3 << 14, (1 << 18) + 1, 1 << 19, 0, -1])
def test_scrypt_refuses_a_weak_odd_or_huge_n(harness, n):
    """N below 2^14, above 2^18 or not a power of two: no key (a file cannot ask for 512 MiB)."""
    assert run(harness, "derive", 1, n, "123456") == "fail"


def test_scrypt_takes_the_limits(harness):
    assert run(harness, "derive", 1, 1 << 14, "x") != "fail"
    assert run(harness, "derive", 1, 1 << 18, "x") == expected(b"x", 1 << 18)


def test_unknown_hash_gives_no_key(harness):
    assert run(harness, "derive", 2, 1 << 14, "123456") == "fail"


@pytest.mark.parametrize("hash_, iterations", [(1, 1 << 14), (0, 1500)])
def test_roundtrip_with_the_right_and_a_wrong_password(harness, hash_, iterations):
    """Encrypted data comes back with the same password, not with another one (both kinds,
    so keyrings written before the patch still open)."""
    assert run(harness, "roundtrip", hash_, iterations, "123456", "123456") == "same"
    assert run(harness, "roundtrip", hash_, iterations, "123456", "123457") == "differs"


def test_roundtrip_fails_cleanly_with_a_refused_n(harness):
    assert run(harness, "roundtrip", 1, 1000, "123456", "123456") == "fail"


def test_writer_marks_scrypt_with_its_n(binary_c):
    """New files: hash byte 1, N = 2^17 in the iteration field, encrypted with scrypt."""
    write = block(binary_c, "gkm_secret_binary_write (", "\n}\n")
    assert "hash_iterations = SCRYPT_N;" in write
    assert "egg_buffer_add_byte (&buffer, HASH_SCRYPT); /* hash */" in write
    assert "encrypt_buffer (&to_encrypt, master, HASH_SCRYPT, salt, hash_iterations)" in write
    assert "g_random_int_range" not in write
    assert re.search(r"#define SCRYPT_N \(1 << 17\)", binary_c)


def test_reader_takes_both_kinds_and_checks_n_before_deriving(binary_c):
    read = block(binary_c, "gkm_secret_binary_read (", "\n}\n")
    assert "(hash != HASH_ITERATED && hash != HASH_SCRYPT)" in read
    check = read.index("if (hash == HASH_SCRYPT && !scrypt_n_valid (hash_iterations))")
    assert check < read.index("decrypt_buffer (&to_decrypt, master, hash, salt, hash_iterations)")


def test_patch_is_listed_and_applied():
    pkgbuild = (KEYRING / "PKGBUILD").read_text()
    assert PATCH.name in pkgbuild
    assert f'patch -Np1 -i "$srcdir/{PATCH.name}"' in pkgbuild
