import { NextResponse } from 'next/server';
import { getAuthSubsystemStatus } from '@/lib/auth/session';
import { getPersistenceStatus } from '@/lib/firebase/runtime-store';
import { getSupabaseStorageStatus } from '@/lib/supabase/storage';
import { getAiProviderStatus } from '@/services/ai/explanation';
import { getScientificBridgeStatus } from '@/services/analytics/pipeline-client';
import { getIntegrationInventory } from '@/services/integrations/boundaries';

export async function GET() {
  const auth = getAuthSubsystemStatus();
  const persistence = getPersistenceStatus();
  const storage = getSupabaseStorageStatus();
  const ai = getAiProviderStatus();
  const bridge = getScientificBridgeStatus();
  const integrations = getIntegrationInventory({
    firebaseAdminConfigured: auth.firebaseAdminConfigured,
    supabaseStorageConfigured: storage.configured,
    groqConfigured: ai.groqConfigured,
    geminiConfigured: ai.geminiConfigured,
    scientificServiceConfigured: bridge.configured,
  });

  return NextResponse.json({
    ok: true,
    service: 'gridpulse-web',
    environment: process.env.NEXT_PUBLIC_APP_ENV ?? 'development',
    auth,
    persistence,
    storage,
    ai,
    scientificBridge: { configured: bridge.configured },
    integrations,
  });
}
