# Proving Queue Runbook

## Alert: HighRabbitMQQueueDepth / ProvingQueueBacklog

**Severity**: page  
**Team**: on-call

### Symptoms
- `rabbitmq_queue_messages{queue="proving"}` > 1000 and growing
- Proving job submission succeeds but completion times increase

### Probable causes (ordered by frequency)
1. Proving workers scaled to zero (autoscaler cost-saving misconfiguration)
2. Proving worker OOM crash loop (check pod restarts)
3. Upstream job submitter burst (legitimate traffic spike)
4. RabbitMQ connection issue isolating workers from queue

### Investigation steps
1. `rabbitmq_queue_messages{queue="proving"}` — current depth and trend
2. `kube_deployment_status_replicas_ready{deployment="proving-worker", namespace="proving"}` — how many workers are actually running
3. `kube_pod_container_status_restarts_total{namespace="proving"}` — crash loops?
4. Recent commits/deploys to `proving-worker` service

### Resolution
- Workers at zero: `kubectl scale deployment/proving-worker --replicas=4 -n proving`
- OOM crash loop: check resource limits, may need a temporary limit bump
- Autoscaler floor was changed: roll back the autoscaler config change

### Post-incident
- Update autoscaler min_node_count to prevent recurrence
- Add alert for `kube_deployment_spec_replicas == 0` on critical deployments
