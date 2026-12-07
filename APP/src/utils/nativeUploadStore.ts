import type { NativeUploadStore } from './scanUpload';
import * as files from 'expo-file-system/legacy';

export async function createNativeUploadStore(requestId: string): Promise<NativeUploadStore> {
  if (!files.cacheDirectory) throw new Error('無法建立圖片暫存檔案。');
  return {
    async create(base64, index) {
      const uri = `${files.cacheDirectory}foodscan-upload-${requestId}-${index}.jpg`;
      try {
        await files.writeAsStringAsync(uri, base64, { encoding: files.EncodingType.Base64 });
        return uri;
      } catch {
        await files.deleteAsync(uri, { idempotent: true }).catch(() => {});
        throw new Error('無法準備圖片檔案，請重新選取照片。');
      }
    },
    async remove(uri) { await files.deleteAsync(uri, { idempotent: true }); },
  };
}
