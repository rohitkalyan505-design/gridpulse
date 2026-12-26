/**
 * GridPulse — Runtime Operational Repository Selector (Stage 5.5 / 5.6)
 *
 * IMPORTANT:
 * - Firestore Admin SDK is NOT installed and .env.local credentials are absent.
 * - Therefore getOperationalRepository() currently returns an explicitly labeled,
 *   empty non-persistent InMemoryOperationalRepository (zero fabricated customer data).
 * - Demo/synthetic fixtures are loaded ONLY when explicitly requested by tests or
 *   when GRIDPULSE_ENABLE_SYNTHETIC_DEMO=true AND never mixed with real tenant IDs.
 */

import { getFirebaseConfigStatus } from '@/lib/firebase/config';
import {
  InMemoryOperationalRepository,
  type OperationalRepository,
} from '@/lib/firebase/repository';

let cachedRepo: InMemoryOperationalRepository | null = null;

export function getOperationalRepository(): OperationalRepository {
  if (!cachedRepo) {
    cachedRepo = new InMemoryOperationalRepository();
  }
  return cachedRepo;
}

export function getPersistenceStatus(): {
  backend: string;
  persistent: boolean;
  firestoreAdminConfigured: boolean;
  syntheticDemoEnabled: boolean;
} {
  const fb = getFirebaseConfigStatus();
  return {
    backend: 'in_memory_non_persistent',
    persistent: false,
    firestoreAdminConfigured: fb.adminConfigured,
    syntheticDemoEnabled: process.env.GRIDPULSE_ENABLE_SYNTHETIC_DEMO === 'true',
  };
}
