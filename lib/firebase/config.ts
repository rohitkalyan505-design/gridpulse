/**
 * GridPulse — Firebase Configuration Boundary (Stage 5.5 / 5.9)
 * Detects real vs .env.example placeholder credentials strictly on the server.
 * Never exports private keys into client bundles or logs secret values.
 *
 * I-01 Note: A legitimate development project named 'gridpulse-dev' is NOT rejected
 * by project ID alone; placeholder detection checks actual API key / private key /
 * client email template markers so real dev credentials work cleanly.
 */

export interface FirebaseServerConfigStatus {
  clientConfigured: boolean;
  adminConfigured: boolean;
  projectId: string | null;
}

function isRealEnvValue(value: string | undefined): value is string {
  if (!value || !value.trim()) return false;
  const lowered = value.toLowerCase();
  return (
    !lowered.includes('placeholder') &&
    !lowered.includes('your_firebase') &&
    !lowered.includes('...')
  );
}

function isRealClientEmail(value: string | undefined): value is string {
  if (!isRealEnvValue(value)) return false;
  return value.includes('@') && value.trim() !== 'firebase-adminsdk@gridpulse-dev.iam.gserviceaccount.com';
}

export function getFirebaseConfigStatus(): FirebaseServerConfigStatus {
  const clientKey = process.env.NEXT_PUBLIC_FIREBASE_API_KEY;
  const clientProject = process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID;
  const adminProject = process.env.FIREBASE_PROJECT_ID;
  const adminEmail = process.env.FIREBASE_CLIENT_EMAIL;
  const adminPrivateKey = process.env.FIREBASE_PRIVATE_KEY;

  const clientConfigured = isRealEnvValue(clientKey) && isRealEnvValue(clientProject);
  const adminConfigured =
    isRealEnvValue(adminProject) &&
    isRealClientEmail(adminEmail) &&
    isRealEnvValue(adminPrivateKey);

  return {
    clientConfigured,
    adminConfigured,
    projectId: adminConfigured
      ? adminProject!
      : clientConfigured
        ? clientProject!
        : null,
  };
}
