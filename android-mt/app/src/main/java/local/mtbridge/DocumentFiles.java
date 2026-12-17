package local.mtbridge;

import android.content.ContentResolver;
import android.database.Cursor;
import android.net.Uri;
import android.os.Environment;
import android.provider.DocumentsContract;
import android.provider.DocumentsContract.Document;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;

/** Read only the document or directory granted by the system picker. */
final class DocumentFiles {
    private DocumentFiles() {}

    // Only the platform external storage provider has this volume:path convention.
    // Never use a provider's arbitrary display name as a filesystem path.
    private static String localPath(Uri uri) {
        if (!"com.android.externalstorage.documents".equals(uri.getAuthority())) return null;
        String id = DocumentsContract.isTreeUri(uri)
            ? DocumentsContract.getTreeDocumentId(uri) : DocumentsContract.getDocumentId(uri);
        int colon = id.indexOf(':');
        if (colon < 0) return null;
        String volume = id.substring(0, colon), relative = id.substring(colon + 1);
        File base;
        if ("primary".equalsIgnoreCase(volume)) base = Environment.getExternalStorageDirectory();
        else if (volume.matches("[0-9a-fA-F]{4}-[0-9a-fA-F]{4}")) base = new File("/storage", volume);
        else return null;
        return new File(base, relative).getPath();
    }

    static String ruleBase(String source, String base, boolean root) {
        // A file grant does not cover siblings. Root can read them for a known local path.
        if (base.isEmpty() && root && source.startsWith("content://")) {
            String local = localPath(Uri.parse(source));
            if (local != null) return new File(local).getParent();
        }
        return base;
    }

    static String displayPath(ContentResolver resolver, Uri uri) throws IOException {
        String path = localPath(uri);
        if (path != null) return path;
        Uri document = DocumentsContract.isTreeUri(uri)
            ? DocumentsContract.buildDocumentUriUsingTree(uri, DocumentsContract.getTreeDocumentId(uri)) : uri;
        try (Cursor cursor = resolver.query(document, new String[]{Document.COLUMN_DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst() && !cursor.isNull(0)) {
                return "系统选择 · " + cursor.getString(0);
            }
        }
        throw new IOException("MTB_DOCUMENT_UNAVAILABLE");
    }

    static byte[] read(ContentResolver resolver, Uri uri) throws IOException {
        try (InputStream input = resolver.openInputStream(uri)) {
            if (input == null) throw new IOException("MTB_DOCUMENT_UNAVAILABLE");
            return SafeFiles.readLimited(input);
        } catch (IOException e) {
            if ("MTB_TOO_LARGE".equals(e.getMessage())) throw e;
            throw new IOException("MTB_DOCUMENT_UNAVAILABLE");
        } catch (RuntimeException e) {
            throw new IOException("MTB_DOCUMENT_UNAVAILABLE");
        }
    }

    static byte[] readRule(ContentResolver resolver, Uri tree, String relative) throws IOException {
        // Document IDs can be opaque. Resolve each name within the granted tree.
        try {
            String id = DocumentsContract.getTreeDocumentId(tree);
            for (String part : relative.split("/", -1)) {
                if (part.isEmpty() || part.equals(".") || part.equals("..")) throw new IOException("MTB_RULE_PATH");
                Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, id);
                id = null;
                String[] columns = {Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME};
                try (Cursor cursor = resolver.query(children, columns, null, null, null)) {
                    while (cursor != null && cursor.moveToNext()) {
                        if (part.equals(cursor.getString(1))) {
                            id = cursor.getString(0);
                            break;
                        }
                    }
                }
                if (id == null) throw new IOException("MTB_RULE_UNAVAILABLE");
            }
            return read(resolver, DocumentsContract.buildDocumentUriUsingTree(tree, id));
        } catch (RuntimeException e) {
            throw new IOException("MTB_RULE_UNAVAILABLE");
        }
    }
}
