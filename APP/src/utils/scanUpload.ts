import { File } from 'expo-file-system';

/** Binary transport changes the wire encoding, never the compressed image bytes. */
export function buildScanUpload(
  metadata: Record<string, unknown>, images: string[],
  options: { cloud: boolean; web: boolean; uris: ReadonlyMap<string, string> },
): { body: string | FormData; contentType?: string; mode: 'json' | 'multipart' } {
  const canUseBinary = options.cloud && images.length > 0
    && (options.web || images.every(image => !!options.uris.get(image)));
  if (!canUseBinary) return {
    body: JSON.stringify({ ...metadata, label_images: images }),
    contentType: 'application/json', mode: 'json',
  };
  const form = new FormData();
  form.append('metadata', JSON.stringify(metadata));
  images.forEach((image, index) => {
    const name = `label-${index + 1}.jpg`;
    if (options.web) {
      const encoded = image.startsWith('data:') ? image.slice(image.indexOf(',') + 1) : image;
      const bytes = Uint8Array.from(atob(encoded), char => char.charCodeAt(0));
      form.append('images', new Blob([bytes], { type: 'image/jpeg' }), name);
    } else {
      // Expo fetch reads native File bytes when serializing the multipart body.
      form.append('images', new File(options.uris.get(image)!));
    }
  });
  // fetch supplies the boundary; manually setting Content-Type would omit it.
  return { body: form, mode: 'multipart' };
}

export interface NativeUploadStore {
  create(base64: string, index: number): Promise<string>;
  remove(uri: string): Promise<void>;
}

/** Older selected images may have only base64. Materialize exact bytes instead of silently using JSON. */
export async function prepareScanUpload(
  metadata: Record<string, unknown>, images: string[],
  options: { cloud: boolean; web: boolean; uris: ReadonlyMap<string, string> },
  files?: NativeUploadStore,
) {
  const uris = new Map(options.uris);
  const temporary: string[] = [];
  const cleanup = async () => { await Promise.allSettled(temporary.map(uri => files!.remove(uri))); };
  try {
    if (options.cloud && !options.web) {
      for (const [index, image] of images.entries()) {
        if (uris.get(image)) continue;
        if (!files) throw new Error('無法準備圖片檔案，請重新選取照片。');
        const encoded = image.startsWith('data:') ? image.slice(image.indexOf(',') + 1) : image;
        const uri = await files.create(encoded, index);
        temporary.push(uri);
        uris.set(image, uri);
      }
    }
    return { ...buildScanUpload(metadata, images, { ...options, uris }), cleanup };
  } catch (error) {
    await cleanup();
    throw error;
  }
}
