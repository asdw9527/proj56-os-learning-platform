#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(void) {
    char line[128];
    if (!fgets(line, sizeof line, stdin))
        return 1;
    const size_t length = strcspn(line, "\n");
    int file = open("/work/demo.txt", O_CREAT | O_TRUNC | O_RDWR, 0644);
    if (file < 0)
        return 1;
    for (size_t offset = 0; offset < length;) {
        ssize_t written = write(file, line + offset, length - offset);
        if (written < 0 && errno == EINTR)
            continue;
        if (written <= 0)
            return 1;
        offset += (size_t)written;
    }
    if (lseek(file, 0, SEEK_SET) != 0)
        return 1;
    char recovered[128];
    size_t recovered_length = 0;
    for (;;) {
        ssize_t count = read(file, recovered + recovered_length, sizeof recovered - recovered_length);
        if (count < 0 && errno == EINTR)
            continue;
        if (count < 0)
            return 1;
        if (count == 0)
            break;
        recovered_length += (size_t)count;
        if (recovered_length == sizeof recovered)
            return 1;
    }
    if (close(file) != 0)
        return 1;
    printf("FILE=%.*s\n", (int)recovered_length, recovered);
    return 0;
}
