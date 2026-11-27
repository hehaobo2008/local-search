import { fileIo as fs } from '@kit.CoreFileKit';

interface ConsentRecord { version: string; acceptedAt: number; }

// Only a local agreement version/time is stored. No document repository or AI
// service is opened while this store checks the first-use decision.
export class LegalConsentStore {
  public static readonly VERSION: string = '2026-10-23-office-1';
  private path: string = '';
  public initialize(filesDir: string): boolean {
    this.path = filesDir + '/legal-consent.json';
    try {
      if (!fs.accessSync(this.path)) return false;
      const record = JSON.parse(fs.readTextSync(this.path)) as ConsentRecord;
      return record.version === LegalConsentStore.VERSION && Number.isFinite(record.acceptedAt) && record.acceptedAt > 0;
    } catch (_) { return false; }
  }
  public accept(): void {
    if (!this.path) throw new Error('consent_not_initialized');
    const temporary = this.path + '.tmp';
    const file = fs.openSync(temporary, fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      const text = JSON.stringify({ version: LegalConsentStore.VERSION, acceptedAt: Date.now() } as ConsentRecord);
      if (fs.writeSync(file.fd, text) !== text.length) throw new Error('consent_write_incomplete');
      fs.fsyncSync(file.fd);
    } finally { fs.closeSync(file); }
    fs.renameSync(temporary, this.path);
  }
  public revoke(): void {
    if (!this.path) throw new Error('consent_not_initialized');
    if (fs.accessSync(this.path)) fs.unlinkSync(this.path);
  }
}
