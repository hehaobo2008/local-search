import { filePreview } from '@kit.PreviewKit';
import { common } from '@kit.AbilityKit';
import { fileUri } from '@kit.CoreFileKit';

export class NativeOfficePreview {
  public static async open(context: common.UIAbilityContext, path: string, title: string, format: string): Promise<void> {
    if (format !== 'doc' && format !== 'ppt') throw new Error('不支持此原文预览格式');
    if (!canIUse('SystemCapability.FileManagement.FilePreview.Core')) throw new Error('当前系统未提供原生文档预览，仍可阅读已提取的文字');
    const uri = fileUri.getUriFromPath(path);
    // No copy, conversion, persistent broad file grant or external viewer Want.
    // PreviewKit delegates access to the specific selected original URI.
    if (!await filePreview.canPreview(context, uri)) throw new Error('系统暂时不能预览此原件，仍可阅读已提取的文字');
    await filePreview.openPreview(context, {uri:uri,title:title,mimeType:format === 'doc' ? 'application/msword' : 'application/vnd.ms-powerpoint'});
  }
}
