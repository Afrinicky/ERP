/**
 * Putting a document in front of the operator, wherever the page is running.
 *
 * In a browser a PDF opens in a tab of its own. The application window has no tabs, and
 * a printer is reached through the operating system, so there the file is handed to the
 * host, which writes it to one folder of its own and opens it in the system's viewer.
 */

function base64Of(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let text = '';
  for (let start = 0; start < bytes.length; start += 0x8000) {
    text += String.fromCharCode(...bytes.subarray(start, start + 0x8000));
  }
  return btoa(text);
}

async function handOver(url: string, filename: string): Promise<void> {
  const open = window.pywebview!.api!.open_document!;
  try {
    const content = base64Of(await (await fetch(url)).arrayBuffer());
    await open(filename, content);
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** Open a document fetched as a blob URL. The URL is released once it is shown. */
export async function showDocument(url: string, name: string): Promise<void> {
  if (!window.pywebview?.api?.open_document) {
    window.open(url, '_blank', 'noreferrer');
    // Revoked once the viewer holds it: a blob URL left behind keeps the whole
    // document in memory for the life of the tab.
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    return;
  }
  await handOver(url, `${name}.pdf`);
}

/** Save a file held as a blob URL: a download in a browser, the system's viewer in the window. */
export async function saveFile(url: string, filename: string): Promise<void> {
  if (window.pywebview?.api?.open_document) {
    await handOver(url, filename);
    return;
  }
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}
