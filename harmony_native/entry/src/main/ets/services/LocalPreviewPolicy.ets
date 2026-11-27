// Rawfile assets and the one intercepted document are the only preview inputs.
export class LocalPreviewPolicy {
  public static isDocument(url: string, folder: string, name: string): boolean {
    if (url === 'https://hcs.local/' + name) return true;
    return /^(?:resource|file):\/\//i.test(url) && url.endsWith('/' + folder + '/' + name) && !/%|\.\./.test(url);
  }
  public static canRequest(url: string, folder: string, name: string): boolean {
    if (LocalPreviewPolicy.isDocument(url, folder, name)) return true;
    if (/^(?:data|blob):/i.test(url)) return true;
    if (!/^(?:resource|file):\/\//i.test(url) || /%|\.\./.test(url)) return false;
    const marker = '/' + folder + '/';const offset = url.lastIndexOf(marker);
    if (offset < 0) return false;
    return /^[A-Za-z0-9_.-]+$/.test(url.slice(offset + marker.length));
  }
  public static canNavigate(url: string, folder: string): boolean {
    const base = url.split('#')[0];
    return /^(?:resource|file):\/\//i.test(base) && base.endsWith('/' + folder + '/viewer.html') && !/%|\.\./.test(base);
  }
}
