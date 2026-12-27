# API types for the screens

`frontend/src/api/schema.d.ts` is written from `backend/openapi.json`. It is committed, so installing and running the app never needs this folder.

After the API description changes, from the repo folder:

```powershell
cd tools\api-types
npm.cmd ci
npm.cmd run generate
```

On Linux and macOS use `npm`. Full CI does the same and fails when the committed file differs.

The generator has its own folder and lock file because it needs TypeScript 5, while the screens use a newer TypeScript.
