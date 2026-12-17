#include <limits.h>
#include <stdio.h>

int main(void) {
    int count;
    if (scanf("%d", &count) != 1)
        return 1;
    int last = INT_MAX;
    /* A positive count makes the signed addition exceed the range of int. */
    printf("SUM=%d\n", last + count);
    return 0;
}
