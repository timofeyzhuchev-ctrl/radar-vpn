package net.radarvpn.tv;

import android.content.SharedPreferences;
import android.security.keystore.*;
import android.util.Base64;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Arrays;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;

final class Vault {
  private static final String ALIAS = "radar.v2";

  private static SecretKey key(boolean create) throws Exception {
    KeyStore store = KeyStore.getInstance("AndroidKeyStore");
    store.load(null);
    SecretKey existing = (SecretKey) store.getKey(ALIAS, null);
    if (existing != null || !create) return existing;
    KeyGenerator gen = KeyGenerator.getInstance("AES", "AndroidKeyStore");
    gen.init(
        new KeyGenParameterSpec.Builder(
                ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build());
    return gen.generateKey();
  }

  static synchronized String seal(String name, String value) throws Exception {
    Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
    cipher.init(Cipher.ENCRYPT_MODE, key(true));
    cipher.updateAAD(name.getBytes(StandardCharsets.UTF_8));
    byte[] message = cipher.doFinal(value.getBytes(StandardCharsets.UTF_8)), iv = cipher.getIV();
    if (iv.length != 12) throw new IllegalStateException();
    byte[] result = Arrays.copyOf(iv, 12 + message.length);
    System.arraycopy(message, 0, result, 12, message.length);
    return Base64.encodeToString(result, Base64.NO_WRAP);
  }

  static synchronized String open(SharedPreferences p, String name) throws Exception {
    String sealed = p.getString("enc." + name, null);
    if (sealed == null) {
      String legacy = p.getString(name, null);
      if (legacy != null
          && !p.edit().putString("enc." + name, seal(name, legacy)).remove(name).commit())
        throw new IllegalStateException();
      return legacy;
    }
    byte[] data = Base64.decode(sealed, Base64.NO_WRAP);
    Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
    cipher.init(Cipher.DECRYPT_MODE, key(false), new GCMParameterSpec(128, data, 0, 12));
    cipher.updateAAD(name.getBytes(StandardCharsets.UTF_8));
    return new String(cipher.doFinal(data, 12, data.length - 12), StandardCharsets.UTF_8);
  }
}
