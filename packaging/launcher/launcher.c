/*
 * SolidEngine.exe: what the installed app's shortcuts and the installer (Velopack) run.
 *
 * It starts python\python.exe by its full path beside itself, never one found on PATH, and hands
 * on nothing from its own command line but "--no-window". Velopack's own calls end at once, except
 * before an uninstall, when the running app is asked to stop.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>

#define LONGEST 32768
/* Velopack kills the call after 30 seconds. A longer stop is left to the next start. */
#define UNINSTALL_WAIT_MS 25000

static void tell(const wchar_t *text)
{
    if (GetEnvironmentVariableW(L"SOLID_NO_POPUP", NULL, 0) == 0)
        MessageBoxW(NULL, text, L"Solid Engine", MB_ICONWARNING | MB_SETFOREGROUND);
}

/* The folder this program is in, with no backslash at the end. */
static int own_folder(wchar_t *folder)
{
    DWORD length = GetModuleFileNameW(NULL, folder, LONGEST);
    wchar_t *last;
    if (length == 0 || length >= LONGEST)
        return 0;
    last = wcsrchr(folder, L'\\');
    if (last == NULL)
        return 0;
    *last = L'\0';
    return 1;
}

/* Where the program runs from: never the program folder, which an update has to rename. */
static void working_folder(wchar_t *folder)
{
    DWORD length = GetEnvironmentVariableW(L"LOCALAPPDATA", folder, LONGEST);
    if (length > 0 && length < LONGEST &&
        wcscat_s(folder, LONGEST, L"\\SolidEngineData") == 0) {
        CreateDirectoryW(folder, NULL);
        if (GetFileAttributesW(folder) != INVALID_FILE_ATTRIBUTES)
            return;
    }
    if (GetSystemDirectoryW(folder, LONGEST) == 0)
        wcscpy_s(folder, LONGEST, L"C:\\");
}

/* Run run_app.py with the given words. Returns the process, or NULL. */
static HANDLE run_app(const wchar_t *words)
{
    static wchar_t here[LONGEST], python[LONGEST], line[LONGEST], folder[LONGEST];
    STARTUPINFOW startup;
    PROCESS_INFORMATION process;

    if (!own_folder(here))
        return NULL;
    if (swprintf_s(python, LONGEST, L"%ls\\python\\python.exe", here) < 0 ||
        swprintf_s(line, LONGEST, L"\"%ls\" \"%ls\\backend\\scripts\\run_app.py\" %ls", python,
                   here, words) < 0)
        return NULL;
    working_folder(folder);

    /* Another Python on this PC must not decide what this one loads. */
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    SetEnvironmentVariableW(L"PYTHONSTARTUP", NULL);
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");

    ZeroMemory(&startup, sizeof startup);
    startup.cb = sizeof startup;
    if (!CreateProcessW(python, line, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, folder, &startup,
                        &process))
        return NULL;
    CloseHandle(process.hThread);
    return process.hProcess;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE before, PWSTR command, int show)
{
    int count = 0;
    wchar_t **words = CommandLineToArgvW(GetCommandLineW(), &count);
    const wchar_t *first = words != NULL && count > 1 ? words[1] : L"";
    HANDLE started;

    (void)instance;
    (void)before;
    (void)command;
    (void)show;

    if (wcsncmp(first, L"--veloapp-", 10) == 0) {
        if (wcscmp(first, L"--veloapp-uninstall") == 0) {
            started = run_app(L"stop");
            if (started != NULL)
                WaitForSingleObject(started, UNINSTALL_WAIT_MS);
        }
        return 0; /* never a window: the installer allows no questions */
    }

    started = run_app(wcscmp(first, L"--no-window") == 0 ? L"start --no-window" : L"start");
    if (started == NULL) {
        tell(L"Solid Engine did not start: a part of the installation is missing. "
             L"Install it again. Your data is not touched.");
        return 1;
    }
    CloseHandle(started);
    return 0;
}
