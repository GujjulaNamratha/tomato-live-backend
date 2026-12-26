from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, Field, AliasChoices, model_validator

class Point(BaseModel):
    lat: float = Field(ge=-85.05112878, le=85.05112878)
    lng: float = Field(ge=-180, le=180, validation_alias=AliasChoices("lng","lon","longitude"))

class Actors(BaseModel):
    riders: int = Field(ge=0,le=1000)
    restaurants: int = Field(ge=0,le=1000)
    customers: int = Field(ge=0,le=1000)
    near: Point
    rider_capacity: int = Field(default=2,ge=1,le=20)

class Item(BaseModel):
    name: str = Field(default="Item",max_length=200)
    quantity: int = Field(default=1,ge=1,le=100,validation_alias=AliasChoices("quantity","qty"))
    price: Decimal | None = Field(default=None,gt=0,decimal_places=2,validation_alias=AliasChoices("price","unit_price","amount"))

class CreateOrder(BaseModel):
    restaurant_id: str = Field(min_length=1,max_length=100)
    items: list[Item] = Field(default_factory=list,max_length=100)
    total: Decimal | None = Field(default=None,gt=0,le=1000000000,decimal_places=2,validation_alias=AliasChoices("total","amount","total_amount"))
    pickup_location: Point | None = Field(default=None,validation_alias=AliasChoices("pickup_location","pickup","restaurant_location"))
    delivery_location: Point | None = Field(default=None,validation_alias=AliasChoices("delivery_location","dropoff_location","dropoff","delivery","destination","customer_location","drop_location","drop","drop_off_location"))
    pickup_lat: float | None = None
    pickup_lng: float | None = None
    delivery_lat: float | None = None
    delivery_lng: float | None = None
    dropoff_lat: float | None = Field(default=None,validation_alias=AliasChoices("dropoff_lat","drop_lat","destination_lat"))
    dropoff_lng: float | None = Field(default=None,validation_alias=AliasChoices("dropoff_lng","drop_lng","destination_lng"))

    @model_validator(mode="after")
    def normalize(self):
        if self.pickup_location is None and self.pickup_lat is not None and self.pickup_lng is not None:
            self.pickup_location=Point(lat=self.pickup_lat,lng=self.pickup_lng)
        if self.delivery_location is None:
            lat=self.delivery_lat if self.delivery_lat is not None else self.dropoff_lat
            lng=self.delivery_lng if self.delivery_lng is not None else self.dropoff_lng
            if lat is not None and lng is not None:
                self.delivery_location=Point(lat=lat,lng=lng)
        if self.items and all(i.price is not None for i in self.items):
            calculated=sum(i.price*i.quantity for i in self.items)
            if self.total is not None and self.total != calculated:
                raise ValueError("total must match item prices")
            self.total=calculated
        if self.total is None or self.total>1000000000:
            raise ValueError("positive total or priced items required")
        return self

class ChangeStatus(BaseModel):
    status: Literal["PLACED","ACCEPTED","READY","PICKED_UP","DELIVERED","CANCELLED"]

class PaymentData(BaseModel):
    order_id: str
    amount: Decimal = Field(gt=0,decimal_places=2)

class Payment(BaseModel):
    id: str = Field(min_length=1,max_length=200)
    type: Literal["payment.succeeded"]
    data: PaymentData

class Ask(BaseModel):
    order_id: str
    question: str = Field(min_length=1,max_length=1000,validation_alias=AliasChoices("question","message","query"))

class Register(BaseModel):
    email: str = Field(min_length=3,max_length=254)
    password: str = Field(min_length=8,max_length=128)
    role: Literal["customer","restaurant","rider"] = "customer"
    location: Point | None = None
    capacity: int = Field(default=2,ge=1,le=10)

class Login(BaseModel):
    email: str
    password: str = Field(max_length=128)
