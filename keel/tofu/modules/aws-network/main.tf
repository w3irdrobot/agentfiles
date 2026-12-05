# The shared network for one fleet's AWS nodes: a VPC with a public subnet,
# an S3 gateway endpoint, and a security group whose members can talk to
# each other while nothing comes in from the internet. Bootstrap SSH access
# for a single node lives in the aws-node module, so closing it never touches
# this shared group.

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_region" "current" {}

resource "aws_vpc" "fleet" {
  cidr_block           = var.vpc_cidr
  enable_dns_hostnames = true
  enable_dns_support   = true

  tags = {
    Name = "${var.name_prefix}-fleet"
  }
}

resource "aws_internet_gateway" "fleet" {
  vpc_id = aws_vpc.fleet.id

  tags = {
    Name = "${var.name_prefix}-fleet"
  }
}

resource "aws_subnet" "public" {
  availability_zone = data.aws_availability_zones.available.names[0]
  cidr_block        = var.subnet_cidr
  vpc_id            = aws_vpc.fleet.id

  tags = {
    Name = "${var.name_prefix}-public"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.fleet.id

  tags = {
    Name = "${var.name_prefix}-public"
  }
}

resource "aws_route" "internet" {
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.fleet.id
  route_table_id         = aws_route_table.public.id
}

resource "aws_route_table_association" "public" {
  route_table_id = aws_route_table.public.id
  subnet_id      = aws_subnet.public.id
}

# A gateway endpoint costs nothing and keeps cache traffic to S3 off the
# public path. It adds its route to the subnet's route table.
resource "aws_vpc_endpoint" "s3" {
  route_table_ids   = [aws_route_table.public.id]
  service_name      = "com.amazonaws.${data.aws_region.current.region}.s3"
  vpc_endpoint_type = "Gateway"
  vpc_id            = aws_vpc.fleet.id

  tags = {
    Name = "${var.name_prefix}-s3"
  }
}

resource "aws_security_group" "members" {
  description = "Traffic between this fleet's nodes; no inbound from the internet"
  name        = "${var.name_prefix}-members"
  vpc_id      = aws_vpc.fleet.id

  ingress {
    description = "From other members of this fleet"
    from_port   = 0
    protocol    = "-1"
    self        = true
    to_port     = 0
  }

  egress {
    cidr_blocks = ["0.0.0.0/0"]
    description = "All outbound"
    from_port   = 0
    protocol    = "-1"
    to_port     = 0
  }

  tags = {
    Name = "${var.name_prefix}-members"
  }
}
