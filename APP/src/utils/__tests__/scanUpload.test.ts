import { File } from 'expo-file-system';
import { buildScanUpload, prepareScanUpload } from '../scanUpload';

jest.mock('expo-file-system', () => ({
  File: class {
    readonly uri: string;
    constructor(uri: string) { this.uri = uri; }
    async bytes() { return new Uint8Array([1, 2, 3]); }
  },
}));

describe('scan upload', () => {
  it('keeps Fog and old native captures on the JSON interface', () => {
    for (const cloud of [false, true]) {
      const result = buildScanUpload({ barcode: 'TEST' }, ['AQID'], { cloud, web: false, uris: new Map() });
      expect(result.mode).toBe('json');
      expect(JSON.parse(result.body as string).label_images).toEqual(['AQID']);
    }
  });

  it('uses exact native files in order and leaves boundary creation to fetch', () => {
    const original = global.FormData;
    const parts: unknown[][] = [];
    global.FormData = class { append(...args: unknown[]) { parts.push(args); } } as unknown as typeof FormData;
    try {
      const meta = { barcode: 'TEST', map_context: { share_observation: false } };
      const result = buildScanUpload(meta, ['first', 'second'], {
        cloud: true, web: false, uris: new Map([['first', 'file:///one.jpg'], ['second', 'file:///two.jpg']]),
      });
      expect(result.mode).toBe('multipart');
      expect(result.contentType).toBeUndefined();
      expect(JSON.parse(parts[0][1] as string)).toEqual(meta);
      const attachments = parts.slice(1).map(part => part[1]);
      expect(attachments.every(file => file instanceof File)).toBe(true);
      expect(attachments.map(file => (file as File).uri)).toEqual(['file:///one.jpg', 'file:///two.jpg']);
    } finally { global.FormData = original; }
  });

  it('materializes an old base64-only photo and never silently sends Cloud JSON', async () => {
    const original = global.FormData;
    global.FormData = class { append() {} } as unknown as typeof FormData;
    const files = { create: jest.fn(async () => 'file:///cache/old.jpg'), remove: jest.fn(async () => {}) };
    try {
      const upload = await prepareScanUpload({ barcode: 'TEST' }, ['data:image/jpeg;base64,AQID'], {
        cloud: true, web: false, uris: new Map(),
      }, files);
      expect(files.create).toHaveBeenCalledWith('AQID', 0);
      expect(upload.mode).toBe('multipart');
      await upload.cleanup();
      expect(files.remove).toHaveBeenCalledWith('file:///cache/old.jpg');
    } finally { global.FormData = original; }
  });

  it('cleans temporary files and reports preparation failure without a JSON retry', async () => {
    const files = { create: jest.fn().mockResolvedValueOnce('file:///one.jpg').mockRejectedValueOnce(new Error('write failed')),
      remove: jest.fn(async () => {}) };
    await expect(prepareScanUpload({}, ['one', 'two'], { cloud: true, web: false, uris: new Map() }, files)).rejects.toThrow('write failed');
    expect(files.remove).toHaveBeenCalledWith('file:///one.jpg');
  });
});
