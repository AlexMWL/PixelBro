package com.alexanderwitlock.pixelbro

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyInfo
import android.security.keystore.KeyProperties
import android.security.keystore.StrongBoxUnavailableException
import android.util.Base64
import okhttp3.Response
import org.json.JSONObject
import java.math.BigInteger
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec

/**
 * This phone's identity with PixelBro: a P-256 signing key kept in Android Keystore (in StrongBox or the secure
 * hardware when the phone has it, so it can never be copied off the device), the device id the server gave it when
 * it paired, and its session cookies.
 *
 * The server binds the pairing to the public key. Its session cookie lasts only minutes; to keep going the app signs
 * a one-time challenge with the private key (`/api/v1/auth/key-login`), exactly like the iPhone app.
 */
object Identity {
    private const val ALIAS = "pixelbro.device.key"
    private lateinit var prefs: SharedPreferences
    private val lock = Any()
    private var cachedCookies: MutableMap<String, String>? = null

    fun init(ctx: Context) {
        prefs = ctx.getSharedPreferences("identity", Context.MODE_PRIVATE)
    }

    // ------------------------------------------------------------------ signing key

    private fun keyStore(): KeyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    private fun privateKey(): PrivateKey {
        val ks = keyStore()
        (ks.getKey(ALIAS, null) as? PrivateKey)?.let { return it }
        fun generate(strongBox: Boolean) {
            val spec = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256)
                .setIsStrongBoxBacked(strongBox)
                .build()
            KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").apply { initialize(spec) }.generateKeyPair()
        }
        try { generate(true) } catch (_: StrongBoxUnavailableException) { generate(false) } catch (_: Exception) { generate(false) }
        return keyStore().getKey(ALIAS, null) as PrivateKey
    }

    /** True when the key lives in secure hardware (StrongBox or the TEE). */
    val hardwareBacked: Boolean
        get() = try {
            val key = privateKey()
            val info = KeyFactory.getInstance(key.algorithm, "AndroidKeyStore").getKeySpec(key, KeyInfo::class.java)
            info.securityLevel == KeyProperties.SECURITY_LEVEL_STRONGBOX || info.securityLevel == KeyProperties.SECURITY_LEVEL_TRUSTED_ENVIRONMENT
        } catch (_: Exception) { false }

    /** Base64 SubjectPublicKeyInfo (DER), the format the server expects at pairing. */
    fun publicKeySPKI(): String {
        privateKey()
        val cert = keyStore().getCertificate(ALIAS)
        return Base64.encodeToString(cert.publicKey.encoded, Base64.NO_WRAP)
    }

    /** ECDSA P-256 / SHA-256 signature, raw r||s (64 bytes), base64: what the server (and WebCrypto) expect. */
    fun sign(message: String): String {
        val der = Signature.getInstance("SHA256withECDSA").run {
            initSign(privateKey())
            update(message.toByteArray(Charsets.UTF_8))
            sign()
        }
        return Base64.encodeToString(derToRaw(der), Base64.NO_WRAP)
    }

    /** ASN.1 SEQUENCE { INTEGER r, INTEGER s } -> 32-byte r || 32-byte s. */
    private fun derToRaw(der: ByteArray): ByteArray {
        var i = 2
        if (der[1].toInt() and 0x80 != 0) i += der[1].toInt() and 0x7f  // long-form length (never for P-256, but be safe)
        fun int(): ByteArray {
            require(der[i].toInt() == 0x02) { "bad signature" }
            val len = der[i + 1].toInt()
            val v = der.copyOfRange(i + 2, i + 2 + len)
            i += 2 + len
            return BigInteger(1, v).toByteArray().let { b ->
                val trimmed = if (b.size > 32) b.copyOfRange(b.size - 32, b.size) else b
                ByteArray(32 - trimmed.size) + trimmed
            }
        }
        return int() + int()
    }

    // ------------------------------------------------------------------ pairing state

    var deviceId: String?
        get() = prefs.getString("device.id", null)
        set(v) { prefs.edit().apply { if (v == null) remove("device.id") else putString("device.id", v) }.apply() }

    val isPaired: Boolean get() = deviceId != null

    /** Forgets the pairing and makes a fresh key, so the old pairing can never be used again. */
    fun reset() {
        deviceId = null
        setCookies(mutableMapOf())
        try { keyStore().deleteEntry(ALIAS) } catch (_: Exception) {}
    }

    // ------------------------------------------------------------------ cookies

    fun cookies(): MutableMap<String, String> = synchronized(lock) {
        cachedCookies?.let { return it }
        val out = mutableMapOf<String, String>()
        prefs.getString("cookies", null)?.let { s ->
            val o = JSONObject(s)
            o.keys().forEach { k -> out[k] = o.getString(k) }
        }
        cachedCookies = out
        out
    }

    fun setCookies(c: MutableMap<String, String>) = synchronized(lock) {
        cachedCookies = c
        prefs.edit().putString("cookies", JSONObject(c as Map<*, *>).toString()).apply()
    }

    fun cookieHeader(): String? {
        val c = cookies()
        if (c.isEmpty()) return null
        return c.toSortedMap().entries.joinToString("; ") { "${it.key}=${it.value}" }
    }

    /** Takes in Set-Cookie headers from a response (rotated session cookie, gate seal, or a deletion). */
    fun absorb(response: Response) {
        val headers = response.headers("Set-Cookie")
        if (headers.isEmpty()) return
        synchronized(lock) {
            val c = cookies().toMutableMap()
            for (h in headers) {
                val parts = h.split(";").map { it.trim() }
                val nv = parts.firstOrNull()?.split("=", limit = 2) ?: continue
                if (nv.size != 2 || nv[0].isEmpty()) continue
                val attrs = parts.drop(1).associate { p -> p.substringBefore("=").lowercase() to p.substringAfter("=", "") }
                val expired = attrs["max-age"]?.toLongOrNull()?.let { it <= 0 } == true ||
                    attrs["expires"]?.let { runCatching { java.util.Date(it).before(java.util.Date()) }.getOrDefault(false) } == true
                if (expired || nv[1].isEmpty() || nv[1] == "\"\"") c.remove(nv[0]) else c[nv[0]] = nv[1]
            }
            setCookies(c)
        }
    }
}
