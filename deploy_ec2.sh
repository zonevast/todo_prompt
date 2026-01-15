#!/bin/bash
# Deploy todo-prompt server to AWS EC2

set -e

# ================================
# CONFIGURATION - UPDATE THESE
# ================================
KEY_NAME="my-key-pair"          # Your AWS key pair name
KEY_PATH="$HOME/.ssh/my-key.pem" # Path to your private key
SECURITY_GROUP="todo-sg"         # Security group name
AMI_ID="ami-0c7217cdde317cfec"  # Ubuntu 22.04 in us-east-1 (change for your region)
INSTANCE_TYPE="t3.micro"        # Free tier eligible
REGION="us-east-1"              # Your AWS region

# Colors for output
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${GREEN}========================================${NC}"
echo -e "${GREEN}   DEPLOY TODO-PROMPT TO EC2${NC}"
echo -e "${GREEN}========================================${NC}"

# ================================
# STEP 1: Create Key Pair (if not exists)
# ================================
echo -e "\n${YELLOW}[1/7] Checking key pair...${NC}"

if aws ec2 describe-key-pairs --key-names "$KEY_NAME" --region "$REGION" 2>/dev/null; then
    echo "✅ Key pair '$KEY_NAME' already exists"
else
    echo "Creating new key pair '$KEY_NAME'..."
    aws ec2 create-key-pair \
        --key-name "$KEY_NAME" \
        --region "$REGION" \
        --query 'KeyMaterial' \
        --output text > "$KEY_PATH"

    chmod 400 "$KEY_PATH"
    echo "✅ Key pair created: $KEY_PATH"
fi

# ================================
# STEP 2: Create Security Group
# ================================
echo -e "\n${YELLOW}[2/7] Creating security group...${NC}"

if aws ec2 describe-security-groups --group-names "$SECURITY_GROUP" --region "$REGION" 2>/dev/null; then
    echo "✅ Security group '$SECURITY_GROUP' already exists"
else
    aws ec2 create-security-group \
        --group-name "$SECURITY_GROUP" \
        --description "Security group for todo-prompt server" \
        --region "$REGION" > /dev/null

    echo "✅ Security group created"
fi

# Allow SSH (port 22)
aws ec2 authorize-security-group-ingress \
    --group-name "$SECURITY_GROUP" \
    --protocol tcp \
    --port 22 \
    --cidr 0.0.0.0/0 \
    --region "$REGION" 2>/dev/null || echo "SSH rule already exists"

# Allow HTTP (port 8000)
aws ec2 authorize-security-group-ingress \
    --group-name "$SECURITY_GROUP" \
    --protocol tcp \
    --port 8000 \
    --cidr 0.0.0.0/0 \
    --region "$REGION" 2>/dev/null || echo "HTTP rule already exists"

echo "✅ Security group configured (ports 22, 8000 open)"

# ================================
# STEP 3: Launch EC2 Instance
# ================================
echo -e "\n${YELLOW}[3/7] Launching EC2 instance...${NC}"

INSTANCE_ID=$(aws ec2 run-instances \
    --image-id "$AMI_ID" \
    --count 1 \
    --instance-type "$INSTANCE_TYPE" \
    --key-name "$KEY_NAME" \
    --security-groups "$SECURITY_GROUP" \
    --region "$REGION" \
    --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=todo-prompt-server}]' \
    --query 'Instances[0].InstanceId' \
    --output text)

echo "✅ Instance launched: $INSTANCE_ID"

# ================================
# STEP 4: Wait for instance to be ready
# ================================
echo -e "\n${YELLOW}[4/7] Waiting for instance to be running...${NC}"

aws ec2 wait instance-running --instance-ids "$INSTANCE_ID" --region "$REGION"

PUBLIC_IP=$(aws ec2 describe-instances \
    --instance-ids "$INSTANCE_ID" \
    --region "$REGION" \
    --query 'Reservations[0].Instances[0].PublicIpAddress' \
    --output text)

echo "✅ Instance is running at: $PUBLIC_IP"

# ================================
# STEP 5: Wait for SSH to be available
# ================================
echo -e "\n${YELLOW}[5/7] Waiting for SSH to be available...${NC}"

for i in {1..30}; do
    if ssh -i "$KEY_PATH" -o StrictHostKeyChecking=no -o ConnectTimeout=5 ubuntu@"$PUBLIC_IP" "echo ready" 2>/dev/null; then
        echo "✅ SSH is ready"
        break
    fi
    echo "Waiting... ($i/30)"
    sleep 2
done

# ================================
# STEP 6: Copy files and setup server
# ================================
echo -e "\n${YELLOW}[6/7] Deploying application...${NC}"

# Create app directory
ssh -i "$KEY_PATH" -o StrictHostKeyChecking=no ubuntu@"$PUBLIC_IP" << 'ENDSSH'
    sudo apt update
    sudo apt install -y python3-pip python3-venv

    mkdir -p ~/todo-prompt
    mkdir -p ~/todo-prompt/data
ENDSSH

# Copy application files
scp -i "$KEY_PATH" -o StrictHostKeyChecking=no \
    /home/yousef/Documents/workspace/todo_prompt/handler.py \
    /home/yousef/Documents/workspace/todo_prompt/requirements.txt \
    /home/yousef/Documents/workspace/todo_prompt/.env \
    /home/yousef/Documents/workspace/todo_prompt/image.png \
    ubuntu@"$PUBLIC_IP":~/todo-prompt/

# Install dependencies and start server
ssh -i "$KEY_PATH" -o StrictHostKeyChecking=no ubuntu@"$PUBLIC_IP" << 'ENDSSH'
    cd ~/todo-prompt

    # Create virtual environment
    python3 -m venv venv
    source venv/bin/activate

    # Install dependencies
    pip install -r requirements.txt

    # Create systemd service
    sudo tee /etc/systemd/system/todo-prompt.service > /dev/null << 'SERVICE'
[Unit]
Description=Todo Prompt Server
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/todo-prompt
Environment="PATH=/home/ubuntu/todo-prompt/venv/bin"
ExecStart=/home/ubuntu/todo-prompt/venv/bin/python handler.py
Restart=always

[Install]
WantedBy=multi-user.target
SERVICE

    # Enable and start service
    sudo systemctl daemon-reload
    sudo systemctl enable todo-prompt
    sudo systemctl start todo-prompt

    # Check status
    sudo systemctl status todo-prompt --no-pager | head -10
ENDSSH

# ================================
# STEP 7: Test deployment
# ================================
echo -e "\n${YELLOW}[7/7] Testing deployment...${NC}"

sleep 5

if curl -s "http://$PUBLIC_IP:8000/resolve?username=Josef2000" > /dev/null; then
    echo "✅ Server is responding!"
else
    echo -e "${RED}❌ Server not responding - check logs${NC}"
    ssh -i "$KEY_PATH" -o StrictHostKeyChecking=no ubuntu@"$PUBLIC_IP" "sudo journalctl -u todo-prompt -n 50 --no-pager"
fi

# ================================
# DONE
# ================================
echo -e "\n${GREEN}========================================${NC}"
echo -e "${GREEN}       DEPLOYMENT COMPLETE${NC}"
echo -e "${GREEN}========================================${NC}"
echo -e "\nServer URL: ${GREEN}http://$PUBLIC_IP:8000${NC}"
echo -e "WebSocket:   ${GREEN}ws://$PUBLIC_IP:8000/ws${NC}"
echo -e "\nTo connect:"
echo -e "  ssh -i $KEY_PATH ubuntu@$PUBLIC_IP"
echo -e "\nTo view logs:"
echo -e "  ssh -i $KEY_PATH ubuntu@$PUBLIC_IP 'sudo journalctl -u todo-prompt -f'"
echo -e "\nTo stop:"
echo -e "  aws ec2 terminate-instances --instance-ids $INSTANCE_ID --region $REGION"
echo -e ""
