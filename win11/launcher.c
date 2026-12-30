/* Vagabrain Windows launcher exe (AI Bootstrap.exe / AI Menu.exe).
   Embeds the canonical .cmd script, stages it under
   %LOCALAPPDATA%\ai-win-runtime\, and runs it with cmd.exe,
   passing through all arguments. Drive-letter independent:
   the script itself locates the AI partition / mount.
   Build: gcc -O2 -static -DMODE_BOOTSTRAP launcher.c icon.o -o "AI Bootstrap.exe"
          gcc -O2 -static -DMODE_MENU      launcher.c icon.o -o "AI Menu.exe"
   --dry-run prints what would run without executing it. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <string.h>

#ifdef MODE_BOOTSTRAP
static const unsigned char script[] = {
#include "bootstrap.inc"
};
static const char *script_name = "bootstrap-ai-win.cmd";
static const char *title = "AI Bootstrap";
#else
static const unsigned char script[] = {
#include "menu.inc"
};
static const char *script_name = "launch-ai-win.cmd";
static const char *title = "AI Menu";
#endif

int main(int argc, char **argv) {
    char local[MAX_PATH], dir[MAX_PATH], path[MAX_PATH], cmd[8192];
    DWORD n = GetEnvironmentVariableA("LOCALAPPDATA", local, sizeof(local));
    if (!n || n >= sizeof(local)) {
        fprintf(stderr, "LOCALAPPDATA not set\n");
        return 1;
    }
    snprintf(dir, sizeof(dir), "%s\\ai-win-runtime", local);
    snprintf(path, sizeof(path), "%s\\%s", dir, script_name);

    int dry = 0;
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], "--dry-run")) dry = 1;

    /* Portable installs record their root here; honor it as AI_ROOT. */
    char rootfile[MAX_PATH], rootbuf[MAX_PATH] = "";
    snprintf(rootfile, sizeof(rootfile), "%s\\ai-root.txt", dir);
    FILE *rf = fopen(rootfile, "rb");
    if (rf) {
        if (fgets(rootbuf, sizeof(rootbuf), rf)) {
            rootbuf[strcspn(rootbuf, "\r\n")] = 0;
            if (rootbuf[0]) SetEnvironmentVariableA("AI_ROOT", rootbuf);
        }
        fclose(rf);
    }

    if (dry) {
        printf("%s (dry-run): would stage embedded %s (%u bytes) to %s\n",
               title, script_name, (unsigned)sizeof(script), path);
        printf("would run: cmd.exe /c \"%s\"", path);
        for (int i = 1; i < argc; i++)
            if (strcmp(argv[i], "--dry-run")) printf(" %s", argv[i]);
        printf("\n");
        if (rootbuf[0]) printf("AI_ROOT from ai-root.txt: %s\n", rootbuf);
        return 0;
    }

    CreateDirectoryA(dir, NULL);
    FILE *f = fopen(path, "wb");
    if (!f) {
        fprintf(stderr, "cannot write %s\n", path);
        return 1;
    }
    fwrite(script, 1, sizeof(script), f);
    fclose(f);

    int off = snprintf(cmd, sizeof(cmd), "cmd.exe /c \"%s\"", path);
    for (int i = 1; i < argc && off < (int)sizeof(cmd) - 2; i++) {
        int need_quote = strchr(argv[i], ' ') != NULL;
        off += snprintf(cmd + off, sizeof(cmd) - off,
                        need_quote ? " \"%s\"" : " %s", argv[i]);
    }

    STARTUPINFOA si = {sizeof(si)};
    PROCESS_INFORMATION pi = {0};
    if (!CreateProcessA(NULL, cmd, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        fprintf(stderr, "CreateProcess failed: %lu\n", GetLastError());
        return 1;
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD rc = 1;
    GetExitCodeProcess(pi.hProcess, &rc);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return (int)rc;
}
