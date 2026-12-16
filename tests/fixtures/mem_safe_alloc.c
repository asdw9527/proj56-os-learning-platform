#include <stdio.h>
#include <stdlib.h>

int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 0 || count > 10000)
        return 1;
    int *values = NULL;
    if (count) {
        values = malloc((size_t)count * sizeof *values);
        if (!values)
            return 1;
    }
    int sum = 0;
    for (int i = 0; i < count; i++) {
        values[i] = i + 1;
        sum += values[i];
    }
    printf("SUM=%d\n", sum);
    free(values);
    values = NULL;
    return 0;
}
