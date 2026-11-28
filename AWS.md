# Deploying to AWS

## Step 0: a zero-spend budget alert, before anything else

Do this first, before you create a single resource.

1. Sign in to the AWS console, open **Billing and Cost Management → Budgets**.
2. **Create budget → Use a template → Zero spend budget**.
3. Budget name `llm-gateway-zero-spend`, set your email, create it.
4. Open the budget → **Edit alert thresholds** and add a second alert at
   `$0.01` actual spend, in addition to the default zero-spend alert.
5. Optional but recommended: **Billing → Cost allocation tags**, activate a tag
   such as `project`, and tag every resource you create below with
   `project=llm-gateway`.

The NVIDIA key is not an AWS resource: inference spend stays $0 because the free
tier does not bill per token, and every cost number in this project is
`simulated_cost_usd`. AWS spend here is only the compute you choose to run.

## What this service needs

- One container listening on port 8000 (`Dockerfile` in this directory).
- A writable directory for SQLite (`data/gateway.db`) if you keep the default
  `DATABASE_URL`.
- `NVIDIA_API_KEY` and the model ids injected as environment variables.

SQLite means **one writer**. Do not run more than one replica against the same
database file.

## Option A: one EC2 instance (simplest, cheapest)

1. Launch a `t4g.small` (Graviton) or `t3.micro` if it is still in the free tier.
2. Security group: allow 8000 from your IP only. Do not open it to `0.0.0.0/0`.
3. Put the key in **Systems Manager → Parameter Store** as a `SecureString`
   named `/llm-gateway/NVIDIA_API_KEY`. Do not put it in user data or the image.
4. Install Docker, then:

   ```bash
   aws ssm get-parameter --name /llm-gateway/NVIDIA_API_KEY \
     --with-decryption --query Parameter.Value --output text > /tmp/key
   export NVIDIA_API_KEY="$(cat /tmp/key)" && rm /tmp/key
   docker build -t llm-gateway .
   docker run -d --name gateway -p 8000:8000 \
     -e NVIDIA_API_KEY -e CHEAP_MODEL -e STRONG_MODEL -e FALLBACK_MODEL \
     -v /srv/gateway/data:/app/data --restart unless-stopped llm-gateway
   ```

5. Stop or terminate the instance when you are done. A stopped instance still
   bills its EBS volume; a terminated one does not.

## Option B: ECS Fargate

- One task, `desiredCount = 1` (SQLite single writer).
- Mount an EFS access point at `/app/data` so the database survives task restarts.
- Inject the key with `secrets` in the task definition, sourced from Secrets
  Manager or SSM. Never in the image or in a plaintext task environment variable.
- Put an Application Load Balancer in front for TLS. An ALB has an hourly cost;
  a single EC2 instance behind no load balancer does not.

## Option C: Lambda + API Gateway

- Container image Lambda works, but SQLite does not: the filesystem is ephemeral
  and `/tmp` is per-instance. Replace `RequestLog` with DynamoDB before choosing
  this path.
- Watch the 29-second API Gateway timeout: the retry budget here can exceed it
  when a provider is slow.

## Cost guardrails

- No NAT gateway (about $32/month). Use a public subnet with a tight security
  group, or a VPC endpoint if you need private networking.
- Set CloudWatch log retention to 7 days.
- One alarm on your budget is worth more than any amount of configuration.

## Before you deploy

- [ ] Zero-spend budget alert exists and is confirmed by email.
- [ ] `NVIDIA_API_KEY` lives in SSM/Secrets Manager, not in the repo or image.
- [ ] `docker run` has a volume for `/app/data`, or you accept losing logs.
- [ ] Security group is not open to the world.
- [ ] You know how to stop the instance, and you will.
