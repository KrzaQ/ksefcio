import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'

export const useAuthStore = defineStore('auth', () => {
  // Session state — memory-only, not persisted
  const signingKey = shallowRef<CryptoKey | null>(null)
  const unwrapKey = shallowRef<CryptoKey | null>(null)
  const certDer = shallowRef<Uint8Array | null>(null)
  const identity = ref<string | null>(null)
  const name = ref<string | null>(null)
  const aesKey = shallowRef<CryptoKey | null>(null)
  /**
   * KSeF access tokens, one per NIP. A KSeF session is bound to the NIP it was
   * opened for. A single shared token let a sync or a send for one company run
   * on the session of whichever company was synced last.
   */
  const ksefTokens = ref<Record<string, string>>({})
  const activeNip = ref<string | null>(null)
  const knownNips = ref<string[]>([])

  const isAuthenticated = computed(() => signingKey.value !== null)

  function login(
    newSigningKey: CryptoKey,
    newUnwrapKey: CryptoKey,
    newCertDer: Uint8Array,
    newIdentity: string,
    newName: string,
    newAesKey: CryptoKey,
  ) {
    signingKey.value = newSigningKey
    unwrapKey.value = newUnwrapKey
    certDer.value = newCertDer
    identity.value = newIdentity
    name.value = newName
    aesKey.value = newAesKey
  }

  function logout() {
    signingKey.value = null
    unwrapKey.value = null
    certDer.value = null
    identity.value = null
    name.value = null
    aesKey.value = null
    ksefTokens.value = {}
    activeNip.value = null
    knownNips.value = []
  }

  return { signingKey, unwrapKey, certDer, identity, name, aesKey, ksefTokens, activeNip, knownNips, isAuthenticated, login, logout }
})
