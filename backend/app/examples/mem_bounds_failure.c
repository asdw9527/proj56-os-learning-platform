#include <stdio.h>
#include <stdlib.h>

int main(void) {
    int count;
    if (scanf("%d", &count) != 1)
        return 1;
    if (count == 0) {
        puts("SUM=0");
        return 0;
    }
    int *values = malloc((size_t)count * sizeof *values);
    if (!values)
        return 1;
    int sum = 0;
    /* 观察最后一次循环访问的下标和分配长度。 */
    for (int i = 0; i <= count; i++) {
        values[i] = i + 1;
        sum += values[i];
    }
    printf("SUM=%d\n", sum);
    free(values);
    return 0;
}
