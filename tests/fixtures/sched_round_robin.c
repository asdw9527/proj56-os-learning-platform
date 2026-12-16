#include <stdio.h>

enum { MAX_TASKS = 8 };

struct task {
    int arrival;
    int remaining;
    int done;
};

struct queue {
    int values[MAX_TASKS];
    int first;
    int size;
};

static void enqueue(struct queue *queue, int task) {
    queue->values[(queue->first + queue->size) % MAX_TASKS] = task;
    queue->size++;
}

static int dequeue(struct queue *queue) {
    int task = queue->values[queue->first];
    queue->first = (queue->first + 1) % MAX_TASKS;
    queue->size--;
    return task;
}

int main(void) {
    struct task tasks[MAX_TASKS] = {0};
    struct queue ready = {0};
    int count, quantum;
    if (scanf("%d %d", &count, &quantum) != 2 ||
        count < 1 || count > MAX_TASKS || quantum < 1 || quantum > 8)
        return 1;
    for (int i = 0; i < count; i++) {
        if (scanf("%d %d", &tasks[i].arrival, &tasks[i].remaining) != 2 ||
            tasks[i].arrival < 0 || tasks[i].arrival > 20 ||
            tasks[i].remaining < 1 || tasks[i].remaining > 8)
            return 1;
    }
    int running = -1, slice = 0, remaining_tasks = count;
    printf("RUN=");
    for (int time = 0; remaining_tasks > 0; time++) {
        for (int i = 0; i < count; i++)
            if (tasks[i].arrival == time)
                enqueue(&ready, i);
        /* New arrivals join ahead of the task whose slice just ended. */
        if (running >= 0 && slice == 0) {
            enqueue(&ready, running);
            running = -1;
        }
        if (running < 0 && ready.size) {
            running = dequeue(&ready);
            slice = quantum;
        }
        printf("%s%d", time ? "," : "", running + 1);
        if (running >= 0) {
            slice--;
            tasks[running].remaining--;
            if (tasks[running].remaining == 0) {
                tasks[running].done = time + 1;
                remaining_tasks--;
                running = -1;
            }
        }
    }
    printf("\nDONE=");
    for (int i = 0; i < count; i++)
        printf("%s%d", i ? "," : "", tasks[i].done);
    putchar('\n');
    return 0;
}
